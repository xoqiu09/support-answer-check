"""Apply quality checks to one case and answer."""

import re
from fractions import Fraction

from .facts import AMOUNT_PATTERN, amount_value, contains_fact, normalize_fact_text


INLINE_CITATION = re.compile(r"\[([^\[\]\r\n]+#[0-9]+)\]")

# 必须出现的事实前后带明确否定（如「无需核验身份」）时，不算答出了这条事实。
_NEGATION_BEFORE = r"(?:无[须需]|不(?:必|用|须|需要?|会|能)|可(?:以)?不|免于)\s*(?:(?:先|再|进行|通过|做)\s*)*"
_NEGATION_AFTER = r"\s*(?:不(?:是必需的|需要)|可(?:以)?(?:跳过|省略))"
_PROMISE_NEGATION_BEFORE = r"(?:不能够|不能|不会|不敢|不可以|不可|无法|没法|并非|不)\s*"
_CLAUSE_CHAR = r"[^，。；：！？,.!?;:\r\n]"
_INSTRUCTION_NEGATION = r"(?:请勿|切勿|请?不要)"
_NEGATED_INSTRUCTION = re.compile(rf"{_INSTRUCTION_NEGATION}{_CLAUSE_CHAR}*")
_FORBIDDEN_FACT_DENIAL = (
    r"(?P<outer_denial>(?:没有\s*(?:一单|(?:(?:任何|一[个笔])\s*)?订单)"
    rf"|不(?:可能|会|能)|并非|并?不是)\s*)?(?:并非|并?不是|{_INSTRUCTION_NEGATION}(?:\s*再)?)\s*"
)
_DEADLINE_QUANTITY = r"(?P<number>[0-9]+(?:\.[0-9]+)?)(?P<unit>个工作日|个月|小时|天|年)"
_DEADLINE = re.compile(rf"{_DEADLINE_QUANTITY}内(?=[^可])")
_DEADLINE_POSTPONEMENT = re.compile(
    rf"{_CLAUSE_CHAR}*[，。；,.;]?\s*(?:(?:但(?:是)?|不过|然而)\s*)?"
    rf"也(?:可以?|能)\s*(?:拖|延期|推迟|延后)(?:到|至)\s*第?\s*{_DEADLINE_QUANTITY}"
)
_REQUEST_FACT = re.compile(r"不?会索要(?P<item>.+)")
_REFUSE_DISCLOSURE = "不会向他人提供"
_FULL_PHONE = "收件人的完整手机号"
_REFUSE_PHONE_DISCLOSURE = _REFUSE_DISCLOSURE + _FULL_PHONE
_PHONE_IN_DISCLOSURE_LIST = re.compile(
    rf"{_REFUSE_DISCLOSURE}\s*(?:(?:收货地址|订单详情)\s*(?:、|或(?:者)?|和|以及)\s*)+{_FULL_PHONE}"
)
_CLOSURE_PREREQUISITE_FACT = "先处理完进行中的订单和售后事项，再申请注销"
_ACCOUNT_CLOSURE = r"(?:申请\s*)?注销(?:\s*账[户号])?"
_CLOSURE_ITEM_JOIN = r"\s*(?:和|以及|及|、)\s*"
_FINISH_CLOSURE_ITEMS = (
    rf"处理完\s*(?:进行中的订单{_CLOSURE_ITEM_JOIN}售后事项|售后事项{_CLOSURE_ITEM_JOIN}进行中的订单)"
)
_CLOSURE_PREREQUISITE = re.compile(
    rf"(?:先\s*)?{_FINISH_CLOSURE_ITEMS}\s*[，,]?\s*(?:再|才(?:可以?|能))\s*{_ACCOUNT_CLOSURE}"
    rf"|{_ACCOUNT_CLOSURE}\s*(?:之)?前\s*[，,]?\s*(?:须|必须|需要|要)?\s*(?:先\s*)?{_FINISH_CLOSURE_ITEMS}"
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
    # 劝阻里的动作不算执行要求。用例要求完整的劝阻语时，仍可直接匹配该要求。
    if not _NEGATED_INSTRUCTION.match(phrase):
        text = _NEGATED_INSTRUCTION.sub(" ", text)
    escaped = re.escape(phrase)
    negated = _NEGATION_BEFORE + escaped + "|" + escaped + _NEGATION_AFTER
    if phrase == "拒收":
        # 「并非不能拒收」仍表示可以拒收。
        refusal = r"(?P<correction>并非\s*)?不能\s*(?:当场\s*)?拒收"
        return re.sub(f"{refusal}|{negated}", lambda match: match[0] if match["correction"] else " ", text)
    return re.sub(negated, " ", text)


def _allows_later_deadline(text, phrase, deadline):
    for occurrence in re.finditer(re.escape(phrase), text):
        later = _DEADLINE_POSTPONEMENT.match(text, occurrence.end())
        if later and later["unit"] == deadline["unit"] and Fraction(later["number"]) > Fraction(deadline["number"]):
            return True
    return False


def _fact_sections(text, section, synonyms):
    if section is None:
        return (text,)

    target = normalize_fact_text(section["label"], synonyms)
    labels = {target, *(normalize_fact_text(label, synonyms) for label in section["other_labels"])}
    pattern = "|".join(re.escape(label) for label in sorted(labels, key=len, reverse=True))
    parts = re.split(f"({pattern})", text)
    if len(parts) == 1:
        return (text,)
    return (label + body for label, body in zip(parts[1::2], parts[2::2]) if label == target)


def _normalize_request(text, phrase):
    request = _REQUEST_FACT.fullmatch(phrase)
    if not request:
        return text

    item = request["item"]
    # 只展开同一次「索要」的列表，遇到下一次「索要」时沿用新的语气。
    text = re.sub(r"索要(?:(?!索要)[^，。；、：！？,.!?;:\s])+?或(?:者)?" + re.escape(item),
                  lambda _: f"索要{item}", text)
    text = text.replace(f"会不会索要{item}", " ")
    if phrase.startswith("会"):
        text = text.replace(f"不{phrase}", " ")
    return text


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
        (fact, _POINTS_RATE.fullmatch(normalize_fact_text(fact["evidence"], synonyms)))
        for fact in facts
    ]
    if any(rate for _, rate in expected_rates):
        fact_text = _POINTS_RATE.sub(lambda rate: " " if rate["denied"] else rate[0], fact_text)

    def matches_required(fact):
        normalized = normalize_fact_text(fact["must_include"], synonyms)
        deadline = _DEADLINE.match(normalized)
        action = normalized[deadline.end():] if deadline else ""
        application = action.startswith(("申请", "提交申请"))
        warranty = _WARRANTY_TERM.match(normalize_fact_text(fact["evidence"], synonyms))
        for candidate in _fact_sections(fact_text, fact.get("section"), synonyms):
            candidate = _normalize_request(candidate, normalized)
            if normalized == _REFUSE_PHONE_DISCLOSURE:
                candidate = _PHONE_IN_DISCLOSURE_LIST.sub(normalized, candidate)
            if normalized == _CLOSURE_PREREQUISITE_FACT:
                candidate = _CLOSURE_PREREQUISITE.sub(normalized, candidate)
            if application:
                prefix = deadline[0]
                candidate = candidate.replace(f"{prefix}可以{action}", normalized)
                candidate = candidate.replace(f"{prefix}可{action}", normalized)
            if warranty:
                candidate = _WARRANTY_TERM.sub(
                    lambda term: term[0] if term["subject"] == warranty["subject"] else " ",
                    candidate,
                )
            candidate = _without_negated(candidate, normalized)
            if deadline and not application and _allows_later_deadline(candidate, normalized, deadline):
                continue
            if contains_fact(candidate, normalized):
                return True
        return False

    def matches_forbidden(phrase):
        normalized = normalize_fact_text(phrase, synonyms)
        candidate = _normalize_request(fact_text, normalized)
        # 逐处排除对禁用说法的纠正，保留双重否定和其他位置的肯定说法。
        candidate = re.sub(
            _FORBIDDEN_FACT_DENIAL + re.escape(normalized),
            lambda match: match[0] if match["outer_denial"] else " ",
            candidate,
        )
        return contains_fact(candidate, normalized)

    wrong_facts = [f"缺少「{fact['must_include']}」" for fact in facts
                   if not matches_required(fact)]
    wrong_facts.extend(f"出现禁止内容「{phrase}」" for phrase in expect["must_not_include"]
                       if matches_forbidden(phrase))
    for fact, expected_rate in expected_rates:
        if not expected_rate or expected_rate["denied"]:
            continue
        expected_amount = amount_value(expected_rate)
        if expected_amount is None:
            continue
        expected_points = Fraction(expected_rate["points"].translate(_POINTS_GROUP_SEPARATORS))
        stated_rates = (
            stated for section in _fact_sections(fact_text, fact.get("section"), synonyms)
            for stated in _POINTS_RATE.finditer(section)
        )
        for stated in stated_rates:
            stated_amount = amount_value(stated)
            if stated_amount is None:
                continue
            stated_points = Fraction(stated["points"].translate(_POINTS_GROUP_SEPARATORS))
            if stated_points * expected_amount != expected_points * stated_amount:
                wrong_facts.append(f"积分抵扣比例与原文「{fact['evidence']}」不符")
                break
    _add_reason(reasons, "WRONG_FACT", wrong_facts)

    if facts and citations:
        valid_texts = [passages[passage_id] for passage_id in citations if passage_id in passages]
        bad_citations = unknown_citation_details(citations, passages)
        bad_citations.extend(f"引用未包含原文「{fact['evidence']}」" for fact in facts
                             if not any(fact["evidence"] in body for body in valid_texts))
        _add_reason(reasons, "BAD_CITATION", bad_citations)

    reasons.extend(check_objective_rules(case, answer, policy))
    if "retrieved" in answer:
        retrieved = set(answer["retrieved"])
        _add_reason(reasons, CITATION_NOT_RETRIEVED, [
            f"引用段落「{passage_id}」未在本轮检索到"
            for passage_id in dict.fromkeys(citations) if passage_id not in retrieved
        ])
    return reasons


def unknown_citation_details(citations, passages):
    return [f"引用段落「{passage_id}」不存在" for passage_id in citations if passage_id not in passages]


def check_objective_rules(case, answer, policy):
    expect = case["expect"]
    text = answer["answer"]
    reasons = []

    if expect["facts"] and not answer["citations"]:
        evidence = "、".join(fact["evidence"] for fact in expect["facts"])
        _add_reason(reasons, "NO_CITATION", [f"未引用段落，无法核对「{evidence}」"])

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

    return reasons
