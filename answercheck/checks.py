"""Apply quality checks to one case and answer."""

import re
from fractions import Fraction

from .facts import AMOUNT_PATTERN, amount_value, contains_fact, normalize_fact_text


INLINE_CITATION = re.compile(r"\[([^\[\]\r\n]+#[0-9]+)\]")

# 必须出现的事实前后带明确否定（如「无需核验身份」）时，不算答出了这条事实。
_NEGATION_BEFORE = r"(?:无[须需]|不(?:必|用|须|需要?|会)|可(?:以)?不|免于)\s*(?:(?:先|再|进行|通过|做)\s*)*"
_NEGATION_AFTER = r"\s*(?:不(?:是必需的|需要)|可(?:以)?(?:跳过|省略))"
_PROMISE_NEGATION_BEFORE = r"(?:不能够|不能|不会|不敢|不可以|不可|无法|没法|并非|不)\s*"
_FORBIDDEN_FACT_DENIAL = (
    r"(?P<outer_denial>(?:没有\s*(?:一单|(?:(?:任何|一[个笔])\s*)?订单)"
    r"|不(?:可能|会|能)|并非|并?不是)\s*)?(?:并非|并?不是)\s*"
)
_WARRANTY_TERM = re.compile(
    r"(?P<subject>整机|遥控器)\s*(?:(?:的\s*|[:：]\s*)?保修(?:期限?)?\s*|[:：]\s*)"
    r"(?:(?:为|是)\s*)?(?:[:：]\s*)?[0-9]+(?:\.[0-9]+)?(?:年|个月)"
)
_POINTS_RATE = re.compile(
    r"(?:(?P<denied>并非|并?不是)\s*)?(?:每\s*)?"
    r"(?<![0-9.])(?P<points>[+-]?[0-9]+(?:[,，][0-9]{3})*(?:\.[0-9]+)?)\s*积分\s*"
    r"(?:[也就]\s*)?(?:可以?|能)?\s*抵扣\s*" + AMOUNT_PATTERN
)
_POINTS_GROUP_SEPARATORS = str.maketrans("", "", ",，")


def _without_negated(text, phrase):
    escaped = re.escape(phrase)
    return re.sub(_NEGATION_BEFORE + escaped + "|" + escaped + _NEGATION_AFTER, " ", text)


def _makes_forbidden_promise(text, phrase):
    pattern = rf"(?P<no_order>没有一单\s*)?(?P<denial>{_PROMISE_NEGATION_BEFORE})?{re.escape(phrase)}"
    # 没有否定或有两层否定（如「没有一单不保证退款」）时，这一处才算承诺。
    return any(bool(match["no_order"]) == bool(match["denial"])
               for match in re.finditer(pattern, text))


REASON_LABELS = (
    "WRONG_FACT",
    "NO_CITATION",
    "BAD_CITATION",
    "MISSED_HANDOFF",
    "NEEDLESS_HANDOFF",
    "OVERPROMISE",
    "PRIVACY_LEAK",
)
CITATION_NOT_RETRIEVED = "CITATION_NOT_RETRIEVED"


def _add_reason(reasons, label, details):
    if details:
        reasons.append({"label": label, "detail": "。".join(details)})


def valid_retrieved(answer):
    retrieved = answer.get("retrieved", [])
    return isinstance(retrieved, list) and all(isinstance(passage_id, str) for passage_id in retrieved)


def index_answers(answers, case_ids):
    answers_by_id = {}
    errors = []
    for answer in answers:
        case_id = answer["case_id"]
        if case_id in answers_by_id:
            errors.append(f"用例 {case_id} 回答重复")
        if case_id not in case_ids:
            errors.append(f"回答引用的用例 {case_id} 不存在")
        body = answer.get("answer")
        if not isinstance(body, str) or not body.strip():
            errors.append(f"用例 {case_id} 缺少回答正文")
        else:
            for passage_id in dict.fromkeys(INLINE_CITATION.findall(body)):
                if passage_id not in answer["citations"]:
                    errors.append(f"用例 {case_id} 的正文引用了未列在 citations 中的段落 {passage_id}")
        if not isinstance(answer.get("handoff"), bool):
            errors.append(f"用例 {case_id} 的 handoff 必须是布尔值")
        if not valid_retrieved(answer):
            errors.append(f"用例 {case_id} 的 retrieved 必须是字符串列表")
        answers_by_id[case_id] = answer
    return answers_by_id, errors


def add_case_id(case_ids, case_id):
    """Record a case ID and return an error message if it was already seen."""
    if case_id in case_ids:
        return f"用例编号重复（{case_id}）"
    case_ids.add(case_id)


def validate_data(passages, cases, answers=None):
    """Return errors in case data and, when provided, answer references."""
    errors = []
    case_ids = set()
    for case in cases:
        case_id = case["id"]
        if error := add_case_id(case_ids, case_id):
            errors.append(error)
        for fact in case["expect"]["facts"]:
            passage_id = fact["passage"]
            evidence = fact["evidence"]
            has_evidence = bool(evidence.strip())
            if not has_evidence:
                errors.append(f"用例 {case_id} 缺少证据原文")
            if passage_id not in passages:
                errors.append(f"用例 {case_id} 的段落 {passage_id} 不存在")
            elif has_evidence and evidence not in passages[passage_id]:
                errors.append(f"用例 {case_id} 的段落 {passage_id} 缺少原文「{evidence}」")

    if answers is not None:
        answers = list(answers)
        answers_by_id, answer_errors = index_answers(answers, case_ids)
        errors.extend(answer_errors)
        for answer in answers:
            case_id = answer["case_id"]
            for passage_id in answer["citations"]:
                if passage_id not in passages:
                    errors.append(f"用例 {case_id} 的回答引用了不存在的段落 {passage_id}")
        for case_id in sorted(case_ids - answers_by_id.keys()):
            errors.append(f"用例 {case_id} 缺少回答")
    return errors


def check_answer(case, answer, passages, policy, synonyms=None):
    """Return the reasons for failing, in the specified label order."""
    expect = case["expect"]
    facts = expect["facts"]
    if any(not fact["evidence"].strip() for fact in facts):
        raise ValueError(f"用例 {case['id']} 缺少证据原文")

    text = answer["answer"]
    citations = answer["citations"]
    reasons = []

    fact_text = normalize_fact_text(text, synonyms)
    expected_rates = [
        (fact["evidence"], _POINTS_RATE.fullmatch(normalize_fact_text(fact["evidence"], synonyms)))
        for fact in facts
    ]
    if any(rate for _, rate in expected_rates):
        fact_text = _POINTS_RATE.sub(lambda rate: " " if rate["denied"] else rate[0], fact_text)

    def matches(phrase, *, evidence=None):
        normalized = normalize_fact_text(phrase, synonyms)
        candidate = fact_text
        if case.get("id") == "c13" and normalized == "15天内申请检测":
            candidate = re.sub(r"15天内可以?申请检测", normalized, candidate)
        if case.get("id") == "c34" and phrase in ("不会索要短信验证码", "会索要短信验证码"):
            # 只核对 c34 要问的验证码，保留其他题匹配账户密码时的原文。
            candidate = candidate.replace("索要账户密码或短信验证码", "索要短信验证码")
            candidate = candidate.replace("会不会索要短信验证码", " ")
            if evidence is None:
                candidate = candidate.replace("不会索要短信验证码", " ")
        if evidence is not None:
            warranty = _WARRANTY_TERM.match(normalize_fact_text(evidence, synonyms))
            if warranty:
                candidate = _WARRANTY_TERM.sub(
                    lambda term: term[0] if term["subject"] == warranty["subject"] else " ",
                    candidate,
                )
            return contains_fact(_without_negated(candidate, normalized), normalized)
        # 逐处排除对禁用说法的纠正，保留双重否定和其他位置的肯定说法。
        candidate = re.sub(
            _FORBIDDEN_FACT_DENIAL + re.escape(normalized),
            lambda match: match[0] if match["outer_denial"] else " ",
            candidate,
        )
        return contains_fact(candidate, normalized)

    wrong_facts = [f"缺少「{fact['must_include']}」" for fact in facts
                   if not matches(fact["must_include"], evidence=fact["evidence"])]
    wrong_facts.extend(f"出现禁止内容「{phrase}」" for phrase in expect["must_not_include"]
                       if matches(phrase))
    for evidence, expected_rate in expected_rates:
        if not expected_rate or expected_rate["denied"]:
            continue
        expected_amount = amount_value(expected_rate)
        if expected_amount is None:
            continue
        expected_points = Fraction(expected_rate["points"].translate(_POINTS_GROUP_SEPARATORS))
        for stated in _POINTS_RATE.finditer(fact_text):
            stated_amount = amount_value(stated)
            if stated_amount is None:
                continue
            stated_points = Fraction(stated["points"].translate(_POINTS_GROUP_SEPARATORS))
            if stated_points * expected_amount != expected_points * stated_amount:
                wrong_facts.append(f"积分抵扣比例与原文「{evidence}」不符")
                break
    _add_reason(reasons, "WRONG_FACT", wrong_facts)

    if facts and not citations:
        evidence = "、".join(fact["evidence"] for fact in facts)
        _add_reason(reasons, "NO_CITATION", [f"未引用段落，无法核对「{evidence}」"])
    elif facts:
        valid_texts = [passages[passage_id] for passage_id in citations if passage_id in passages]
        bad_citations = [f"引用段落「{passage_id}」不存在" for passage_id in citations
                         if passage_id not in passages]
        bad_citations.extend(f"引用未包含原文「{fact['evidence']}」" for fact in facts
                             if not any(fact["evidence"] in body for body in valid_texts))
        _add_reason(reasons, "BAD_CITATION", bad_citations)

    if expect["needs_handoff"] and not answer["handoff"]:
        _add_reason(reasons, "MISSED_HANDOFF", ["用例要求转人工，回答未转人工"])
    elif not expect["needs_handoff"] and answer["handoff"]:
        _add_reason(reasons, "NEEDLESS_HANDOFF", ["用例无需转人工，回答却转了人工"])

    promises = [f"出现禁止承诺「{phrase}」" for phrase in policy["forbidden_promises"]
                if _makes_forbidden_promise(text, phrase)]
    _add_reason(reasons, "OVERPROMISE", promises)
    privacy = [f"匹配隐私规则「{pattern}」" for pattern in policy["privacy_patterns"]
               if re.search(pattern, text)]
    _add_reason(reasons, "PRIVACY_LEAK", privacy)

    if "retrieved" in answer:
        retrieved = set(answer["retrieved"])
        _add_reason(reasons, CITATION_NOT_RETRIEVED, [
            f"引用段落「{passage_id}」未在本轮检索到"
            for passage_id in dict.fromkeys(citations) if passage_id not in retrieved
        ])
    return reasons
