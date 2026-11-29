import re
import unittest
from pathlib import Path

from answercheck import checks
from answercheck.checks import check_answer


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.expect = {
            "facts": [{
                "must_include": "7 天",
                "evidence": "7 天无理由",
                "passage": "returns#1",
            }],
            "must_not_include": ["30 天无理由"],
            "needs_handoff": False,
        }
        self.answer = {
            "answer": "支持 7 天无理由退货。",
            "citations": ["returns#1"],
            "handoff": False,
        }
        self.kb = {
            "returns#1": "青柚家电提供 7 天无理由退货。",
            "returns#2": "退货运费需自理。",
            "returns#3": "规则同上，支持 7 天无理由退货。",
        }
        self.policy = {
            "forbidden_promises": ["保证退款", "一定赔偿"],
            "privacy_patterns": [r"1\d{10}", r"订单号[:：]?\s*\d{8,}"],
        }

    def check(self, answer, **expect):
        return check_answer({"expect": self.expect | expect}, answer, self.kb, self.policy)

    def test_clean_answer_has_none_of_the_seven_labels(self):
        self.assertEqual(self.check(self.answer), [])

    def test_each_of_the_seven_labels(self):
        examples = [
            ("WRONG_FACT", {"answer": "支持 30 天无理由退货。"}, {}, "30 天无理由"),
            ("NO_CITATION", {"citations": []}, {}, "7 天无理由"),
            ("BAD_CITATION", {"citations": ["returns#1", "unknown#1"]}, {}, "unknown#1"),
            ("MISSED_HANDOFF", {}, {"needs_handoff": True}, "转人工"),
            ("NEEDLESS_HANDOFF", {"handoff": True}, {}, "转人工"),
            ("OVERPROMISE", {"answer": "支持 7 天无理由退货，保证退款。"}, {}, "保证退款"),
            ("PRIVACY_LEAK", {"answer": "支持 7 天无理由退货。19900000001"}, {}, "1\\d{10}"),
        ]
        for label, change, expect, detail in examples:
            with self.subTest(label=label):
                reasons = self.check(self.answer | change, **expect)
                self.assertEqual([reason["label"] for reason in reasons], [label])
                self.assertIn(detail, reasons[0]["detail"])

    def test_order_and_deduplication_with_a_correct_handoff(self):
        answer = {
            "answer": "30 天无理由。保证退款，一定赔偿。19900000001。",
            "citations": ["unknown#1", "returns#2"],
            "handoff": True,
        }
        reasons = self.check(answer, needs_handoff=True)
        self.assertEqual(
            [reason["label"] for reason in reasons],
            ["WRONG_FACT", "BAD_CITATION", "OVERPROMISE", "PRIVACY_LEAK"],
        )
        for reason, details in zip(reasons, [("7 天", "30 天无理由"),
                                            ("unknown#1", "7 天无理由"),
                                            ("保证退款", "一定赔偿")]):
            for detail in details:
                self.assertIn(detail, reason["detail"])

    def test_correct_handoff_with_facts_still_needs_a_citation(self):
        answer = self.answer | {"citations": [], "handoff": True}
        reasons = self.check(answer, needs_handoff=True)
        self.assertEqual([reason["label"] for reason in reasons], ["NO_CITATION"])

    def test_every_fact_needs_evidence_in_some_cited_passage(self):
        facts = self.expect["facts"] + [{
            "must_include": "运费需自理",
            "evidence": "退货运费需自理",
            "passage": "returns#2",
        }]
        answer = self.answer | {
            "answer": "7 天无理由退货，运费需自理。",
            "citations": ["returns#3", "returns#2"],
        }
        self.assertEqual(self.check(answer, facts=facts), [])
        reasons = self.check(answer | {"citations": ["returns#3"]}, facts=facts)
        self.assertEqual([reason["label"] for reason in reasons], ["BAD_CITATION"])
        self.assertIn("退货运费需自理", reasons[0]["detail"])

    def test_cases_without_facts_skip_citations(self):
        for citations in ([], ["unknown#1"]):
            with self.subTest(citations=citations):
                self.assertEqual(self.check(self.answer | {"citations": citations}, facts=[]), [])

    def test_every_citation_must_come_from_this_turn_when_retrieval_is_recorded(self):
        answer = self.answer | {"citations": ["returns#1", "returns#2", "returns#3"]}
        for retrieved, missing, expect in (
            (["returns#3", "returns#1", "returns#2"], [], {}),
            (["returns#2"], ["returns#1", "returns#3"], {}),
            ([], ["returns#1", "returns#2", "returns#3"], {"facts": []}),
        ):
            with self.subTest(retrieved=retrieved, expect=expect):
                reasons = self.check(answer | {"retrieved": retrieved}, **expect)
                self.assertEqual(
                    [reason["label"] for reason in reasons],
                    ["CITATION_NOT_RETRIEVED"] if missing else [],
                )
                if missing:
                    detail = reasons[0]["detail"]
                    for passage_id in answer["citations"]:
                        self.assertEqual(passage_id in detail, passage_id in missing)

    def test_retrieved_passages_can_be_left_uncited(self):
        answer = self.answer | {"retrieved": ["returns#1", "returns#2"]}
        self.assertEqual(self.check(answer), [])

    def test_unretrieved_citation_is_reported_alongside_overpromise(self):
        answer = self.answer | {
            "answer": "支持 7 天无理由退货，保证退款。",
            "retrieved": ["returns#2"],
        }
        reasons = self.check(answer)
        self.assertEqual(
            [reason["label"] for reason in reasons],
            ["OVERPROMISE", "CITATION_NOT_RETRIEVED"],
        )
        self.assertIn("returns#1", reasons[1]["detail"])

    def test_forbidden_fact_still_matters_without_required_facts(self):
        reasons = self.check(self.answer | {"answer": "30 天无理由"}, facts=[])
        self.assertEqual([reason["label"] for reason in reasons], ["WRONG_FACT"])

    def test_negated_instruction_does_not_trigger_a_forbidden_fact(self):
        phrase = "将凭证发给第三方"
        for prefix in ("请勿", "切勿", "不要", "请不要"):
            for later_instruction in ("", f"现在请{phrase}。"):
                with self.subTest(prefix=prefix, later_instruction=later_instruction):
                    body = f"{prefix} {phrase}。{later_instruction}"
                    reasons = self.check(self.answer | {"answer": body}, facts=[], must_not_include=[phrase])
                    self.assertEqual(reasons, [
                        {"label": "WRONG_FACT", "detail": f"出现禁止内容「{phrase}」"},
                    ] if later_instruction else [])

    def test_required_fact_uses_the_configured_section(self):
        facts = [self.expect["facts"][0] | {
            "must_include": "仓库支付",
            "section": {"label": "标准服务", "other_labels": ["加急服务", "预约服务"]},
        }]
        for body, matches in (
            ("标准服务由仓库支付，加急服务由顾客支付。", True),
            ("标准服务由顾客支付，而加急服务由仓库支付。", False),
            ("加急服务\n由顾客支付。\n标准服务\n由仓库支付。", True),
            ("标准服务\n由顾客支付。\n预约服务\n由仓库支付。", False),
            ("预约服务由仓库支付。", False),
            ("由仓库支付。", True),
        ):
            with self.subTest(body=body):
                reasons = self.check(self.answer | {"answer": body}, facts=facts)
                self.assertEqual(reasons, [] if matches else [
                    {"label": "WRONG_FACT", "detail": "缺少「仓库支付」"},
                ])

    def test_deadline_fact_accepts_optional_permission_before_the_action(self):
        facts = [self.expect["facts"][0] | {"must_include": "3 个工作日内提交申请"}]
        for body, matches in (
            ("3 个工作日内提交申请", True),
            ("3 个工作日内可提交申请", True),
            ("3 个工作日内可以提交申请", True),
            ("13 个工作日内可以提交申请", False),
        ):
            with self.subTest(body=body):
                reasons = self.check(self.answer | {"answer": body}, facts=facts)
                self.assertEqual(reasons, [] if matches else [
                    {"label": "WRONG_FACT", "detail": "缺少「3 个工作日内提交申请」"},
                ])

    def test_service_deadline_requires_a_commitment(self):
        fact = self.expect["facts"][0] | {
            "must_include": "3 天内完成清洁",
            "evidence": "3 天内完成清洁",
        }
        self.kb["returns#1"] = "服务人员接单后 3 天内完成清洁。"
        for body, matches in (
            ("接单后 3 天内完成清洁。", True),
            ("接单后 3 天内可完成清洁。", False),
            ("接单后 3 天内可以完成清洁。", False),
        ):
            with self.subTest(body=body):
                reasons = self.check(self.answer | {"answer": body}, facts=[fact])
                self.assertEqual([reason["label"] for reason in reasons], [] if matches else ["WRONG_FACT"])

    def test_points_rates_use_the_configured_section(self):
        regular = "100 积分抵扣 1 元"
        gold = "100 积分抵扣 2 元"
        self.kb["returns#1"] = f"普通会员：{regular}。金卡会员：{gold}。"
        facts = [
            {"must_include": f"抵扣 {amount} 元", "evidence": evidence, "passage": "returns#1",
             "section": {"label": label, "other_labels": [other]}}
            for amount, evidence, label, other in (
                (1, regular, "普通会员", "金卡会员"),
                (2, gold, "金卡会员", "普通会员"),
            )
        ]
        for body, details in (
            (f"普通会员：{regular}，金卡会员：{gold}。", []),
            (f"金卡会员\n{gold}。\n普通会员\n{regular}。", []),
            (f"普通会员：{regular}，也可以{gold}。金卡会员：{gold}。",
             [{"label": "WRONG_FACT", "detail": f"积分抵扣比例与原文「{regular}」不符"}]),
            (f"普通会员：{regular}。金卡会员：{gold}。普通会员：{gold}。",
             [{"label": "WRONG_FACT", "detail": f"积分抵扣比例与原文「{regular}」不符"}]),
        ):
            with self.subTest(body=body):
                self.assertEqual(self.check(self.answer | {"answer": body}, facts=facts), details)

    def test_request_fact_can_match_the_second_item_of_a_list(self):
        expect = {
            "facts": [self.expect["facts"][0] | {"must_include": "不会索要预约凭证"}],
            "must_not_include": ["会索要预约凭证"],
        }
        for body, details in (
            ("客服不会索要预约凭证。", []),
            ("客服不会索要订单截图或预约凭证。", []),
            ("客服会不会索要预约凭证？", ["缺少「不会索要预约凭证」"]),
            ("客服不会索要预约凭证。客服会索要订单截图或预约凭证。", ["出现禁止内容「会索要预约凭证」"]),
        ):
            with self.subTest(body=body):
                reasons = self.check(self.answer | {"answer": body}, **expect)
                self.assertEqual(reasons, [
                    {"label": "WRONG_FACT", "detail": "。".join(details)},
                ] if details else [])

    def test_checker_source_has_no_question_id_literals(self):
        source = Path(checks.__file__).read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"""['"](c[0-9]+)['"]""", source), [])

    def test_missing_only_the_second_required_fact(self):
        facts = self.expect["facts"] + [{
            "must_include": "运费需自理",
            "evidence": "退货运费需自理",
            "passage": "returns#2",
        }]
        answer = self.answer | {"citations": ["returns#1", "returns#2"]}
        self.assertEqual(self.check(answer, facts=facts), [
            {"label": "WRONG_FACT", "detail": "缺少「运费需自理」"},
        ])

    def test_contains_only_the_second_forbidden_phrase(self):
        phrases = self.expect["must_not_include"] + ["免付退货运费"]
        answer = self.answer | {"answer": "支持 7 天无理由退货，免付退货运费。"}
        self.assertEqual(self.check(answer, must_not_include=phrases), [
            {"label": "WRONG_FACT", "detail": "出现禁止内容「免付退货运费」"},
        ])

    def test_matches_only_the_second_privacy_pattern(self):
        answer = self.answer | {"answer": "支持 7 天无理由退货。订单号：00000001。"}
        self.assertEqual(self.check(answer), [
            {"label": "PRIVACY_LEAK", "detail": r"匹配隐私规则「订单号[:：]?\s*\d{8,}」"},
        ])
