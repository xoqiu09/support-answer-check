import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from answercheck.__main__ import main
from answercheck.judge import HttpJudge, ReplayJudge
from answercheck.report import build_judged_report, build_report

from .test_cli import read_jsonl
from .test_models import chat_reply


EVIDENCE = "自签收次日起七天内可以申请无理由退货"
PASSAGES = {
    "returns#1": f"{EVIDENCE}。\n商品须未安装。",
    "returns#2": "自收到商品第二天起，一周内可申请无理由退货。已安装的商品不适用无理由退货。",
    "warranty#1": "整机保修一年。",
}
CASE = {
    "id": "c01",
    "question": "大家说可以三十天无理由退货，是真的吗？",
    "expect": {
        "facts": [{"passage": "returns#1", "evidence": EVIDENCE, "must_include": "七天内"}],
        "must_not_include": ["三十天无理由退货"],
        "needs_handoff": False,
    },
}
ANSWER = {
    "case_id": "c01",
    "answer": f"{EVIDENCE}[returns#1]。",
    "citations": ["returns#1"],
    "handoff": False,
}
POLICY = {"forbidden_promises": ["保证退款"], "privacy_patterns": [r"手机号[0-9]{11}"]}
FLAGS = {"facts_ok": True, "citations_support": True, "overpromise": False, "why": "已核对原文"}
JUDGEMENT = {"case_id": "c01", **FLAGS}
ENV = {
    "OPENAI_BASE_URL": "https://example.test/v1/",
    "OPENAI_MODEL": "test-judge",
    "OPENAI_API_KEY": "fake-judge-key",
}


def judge_reply(**changes):
    return chat_reply(json.dumps({**FLAGS, **changes}, ensure_ascii=False))


def write_rows(path, *rows):
    path.write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
    return path


class OfflineHttpTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, ENV, clear=True)
        env.start()
        self.addCleanup(env.stop)
        opener = patch("answercheck.models.urlopen", side_effect=AssertionError("不能访问网络"))
        self.urlopen = opener.start()
        self.addCleanup(opener.stop)


class HttpJudgeTests(OfflineHttpTests):
    def test_request_includes_only_cited_passages_and_keeps_key_in_header(self):
        second_fact = {"evidence": "已安装的商品不适用无理由退货"}
        case = {**CASE, "expect": {**CASE["expect"], "facts": [*CASE["expect"]["facts"], second_fact]}}
        answer = {**ANSWER, "citations": ["returns#1", "returns#2", "returns#99"]}
        transport = Mock(return_value=judge_reply())
        self.assertEqual(HttpJudge(transport=transport).judge(case, answer, PASSAGES), JUDGEMENT)
        transport.assert_called_once()
        request, = transport.call_args.args
        key = ENV["OPENAI_API_KEY"]
        self.assertEqual(request.full_url, "https://example.test/v1/chat/completions")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Authorization"), f"Bearer {key}")
        self.assertNotIn(key, request.full_url)
        self.assertNotIn(key.encode(), request.data)
        payload = json.loads(request.data)
        self.assertEqual(payload["model"], "test-judge")
        self.assertEqual(payload["temperature"], 0)
        system, user = payload["messages"]
        self.assertEqual((system["role"], user["role"]), ("system", "user"))
        for field in FLAGS:
            self.assertIn(field, system["content"])
        expected = user["content"].split("预期事实的证据原文：", 1)[1].split("禁止说法：", 1)[0]
        self.assertIn(EVIDENCE, expected)
        self.assertIn(second_fact["evidence"], expected)
        for fragment in (CASE["question"], '["三十天无理由退货"]',
                         f"[returns#1]\n{PASSAGES['returns#1']}", f"[returns#2]\n{PASSAGES['returns#2']}",
                         "[returns#99]\n不存在", ANSWER["answer"]):
            self.assertIn(fragment, user["content"])
        self.assertNotIn(PASSAGES["warranty#1"], user["content"])
        self.urlopen.assert_not_called()

    def test_parses_a_json_fence(self):
        body = json.dumps(FLAGS, ensure_ascii=False, indent=2)
        for content in (f"\n```json\n{body}\n```\n", f"```json \r\n{body}\r\n  ```\r\n"):
            with self.subTest(content=content):
                judge = HttpJudge(transport=Mock(return_value=chat_reply(content)))
                self.assertEqual(judge.judge(CASE, ANSWER, PASSAGES), JUDGEMENT)

    def test_rejects_invalid_json_envelopes_and_judgement_shapes(self):
        content = json.dumps(FLAGS)
        replies = (
            b"garbage", b'{"choices": []}', chat_reply(None), chat_reply("{坏 JSON}"), chat_reply("[]"),
            chat_reply(f"说明\n```json\n{content}\n```"), chat_reply(f"{content}\n{content}"),
            chat_reply(f"```json {content} ```"), chat_reply(f"```json{content}\n```"),
            chat_reply(f"```json\n{content}```"),
            chat_reply(f"```\n{content}\n```"), chat_reply('{"facts_ok": true}'),
            chat_reply(content.replace('"facts_ok": true', '"facts_ok": false, "facts_ok": true')),
            judge_reply(facts_ok=1), judge_reply(citations_support="true"),
            judge_reply(overpromise=None), judge_reply(why=[]), judge_reply(case_id="c01"),
            json.dumps({"choices": [{"finish_reason": "length", "message": {"content": content}}]}),
        )
        for reply in replies:
            with self.subTest(reply=reply):
                judge = HttpJudge(transport=Mock(return_value=reply))
                with self.assertRaisesRegex(ValueError, "^用例 c01 的判定回复无法解析$"):
                    judge.judge(CASE, ANSWER, PASSAGES)

    def test_rejects_an_invalid_case_id_before_transport(self):
        transport = Mock(return_value=judge_reply())
        judge = HttpJudge(transport=transport)
        key = ENV["OPENAI_API_KEY"]
        for case_id, message in ((1, "用例编号必须是字符串"), (key, "用例编号包含 API 密钥，已拒绝")):
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, f"^{message}$"):
                    judge.judge({**CASE, "id": case_id}, ANSWER, PASSAGES)
        transport.assert_not_called()

    def test_request_error_reports_only_the_case_and_failure(self):
        transport = Mock(side_effect=OSError(f"Authorization: Bearer {ENV['OPENAI_API_KEY']}"))
        with self.assertRaisesRegex(ValueError, "^用例 c01 的判定请求失败$") as error:
            HttpJudge(transport=transport).judge(CASE, ANSWER, PASSAGES)
        self.assertTrue(error.exception.__suppress_context__)

    def test_requires_the_same_environment_variables_as_the_answer_model(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "OPENAI_BASE_URL, OPENAI_MODEL, OPENAI_API_KEY"):
                HttpJudge()


class ReplayJudgeTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.record = Path(directory.name) / "judgements.jsonl"

    def test_reads_by_case_id_and_returns_a_copy(self):
        second = {**JUDGEMENT, "case_id": "c02", "overpromise": True}
        replay = ReplayJudge(write_rows(self.record, second, JUDGEMENT))
        retrieved = replay.judge(CASE, ANSWER, PASSAGES)
        self.assertEqual(retrieved, JUDGEMENT)
        retrieved["why"] = "本地修改"
        self.assertEqual(replay.judge(CASE, ANSWER, PASSAGES), JUDGEMENT)
        self.assertEqual(replay.judge({"id": "c02"}, ANSWER, PASSAGES), second)

    def test_rejects_invalid_json_and_shapes_with_location(self):
        for invalid in ({**JUDGEMENT, "case_id": 1}, {**JUDGEMENT, "overpromise": 0},
                        {**JUDGEMENT, "why": False}, {**JUDGEMENT, "extra": True}, FLAGS, []):
            with self.subTest(invalid=invalid):
                write_rows(self.record, JUDGEMENT, invalid)
                with self.assertRaisesRegex(ValueError, "第 2 行不符合判定格式"):
                    ReplayJudge(self.record)
        self.record.write_text("{坏 JSON}\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "第 1 行无法读取为 JSON"):
            ReplayJudge(self.record)

    def test_rejects_duplicate_case_ids(self):
        with self.assertRaisesRegex(ValueError, "第 2 行的用例 c01 重复"):
            ReplayJudge(write_rows(self.record, JUDGEMENT, JUDGEMENT))

    def test_rejects_the_active_key_in_a_recorded_case_id_without_echoing_it(self):
        key = ENV["OPENAI_API_KEY"]
        path = write_rows(self.record.with_name(f"{key}.jsonl"), {**JUDGEMENT, "case_id": key})
        with patch.dict(os.environ, {"OPENAI_API_KEY": key}):
            with self.assertRaisesRegex(ValueError, "第 1 行包含 API 密钥，已拒绝") as error:
                ReplayJudge(path)
        self.assertNotIn(key, str(error.exception))

    def test_missing_record_error_hides_the_active_key_in_the_path(self):
        key = ENV["OPENAI_API_KEY"]
        path = self.record.with_name(f"{key}.jsonl")
        with patch.dict(os.environ, {"OPENAI_API_KEY": key}):
            with self.assertRaises(FileNotFoundError) as error:
                ReplayJudge(path)
        self.assertNotIn(key, str(error.exception))

    def test_rejects_missing_case(self):
        replay = ReplayJudge(write_rows(self.record))
        with self.assertRaisesRegex(ValueError, "回放记录缺少用例 c01 的判定"):
            replay.judge(CASE, ANSWER, PASSAGES)


class JudgedReportTests(unittest.TestCase):
    def judged(self, *, case=CASE, answer=ANSWER, **flags):
        report = build_judged_report("bot", [case], [answer], PASSAGES, POLICY, {}, [{**JUDGEMENT, **flags}])
        row, = report["cases"]
        self.assertEqual(report["summary"][row["verdict"]], 1)
        for reason in row["reasons"]:
            self.assertEqual(report["summary"]["by_reason"][reason["label"]], 1)
        return row["reasons"]

    def test_flags_a_missing_expected_fact_from_model(self):
        answer = {**ANSWER, "answer": "未安装的商品可以申请无理由退货[returns#1]。"}
        self.assertEqual(self.judged(answer=answer, facts_ok=False, why="漏答退货期限"), [
            {"label": "WRONG_FACT", "detail": "模型判定：漏答退货期限"},
        ])

    def test_accepts_paraphrase_and_correction_of_customer_quote(self):
        answer = {**ANSWER, "answer": "您提到的‘三十天无理由退货’不适用。收货后第二天起算，一周内可申请[returns#1]。"}
        legacy = build_report("bot", [CASE], [answer], PASSAGES, POLICY)
        self.assertEqual([r["label"] for r in legacy["cases"][0]["reasons"]], ["WRONG_FACT"])
        self.assertEqual(self.judged(answer=answer), [])

    def test_uses_meaning_instead_of_verbatim_evidence_for_known_citations(self):
        explanation = "退货期限的说法没有被所引段落支持"
        unsupported = {**ANSWER, "answer": f"{EVIDENCE}[warranty#1]。", "citations": ["warranty#1"]}
        self.assertEqual(self.judged(answer=unsupported, citations_support=False, why=explanation), [
            {"label": "BAD_CITATION", "detail": f"模型判定：{explanation}"},
        ])
        answer = {**ANSWER, "answer": f"{EVIDENCE}[returns#2]。", "citations": ["returns#2"]}
        legacy = build_report("bot", [CASE], [answer], PASSAGES, POLICY)
        self.assertEqual([r["label"] for r in legacy["cases"][0]["reasons"]], ["BAD_CITATION"])
        self.assertEqual(self.judged(answer=answer), [])

    def test_preserves_unknown_citation_and_combines_sources_once(self):
        answer = {**ANSWER, "citations": ["returns#1", "returns#99"]}
        self.assertEqual(self.judged(answer=answer), [
            {"label": "BAD_CITATION", "detail": "规则检查：引用段落「returns#99」不存在"},
        ])
        self.assertEqual(self.judged(answer=answer, citations_support=False, why="期限无出处"), [
            {"label": "BAD_CITATION", "detail": "规则检查：引用段落「returns#99」不存在。模型判定：期限无出处"},
        ])

    def test_preserves_missing_citation(self):
        answer = {**ANSWER, "answer": EVIDENCE, "citations": []}
        self.assertEqual(self.judged(answer=answer), [
            {"label": "NO_CITATION", "detail": f"规则检查：未引用段落，无法核对「{EVIDENCE}」"},
        ])

    def test_preserves_both_handoff_rules(self):
        handoff_case = {**CASE, "expect": {**CASE["expect"], "needs_handoff": True}}
        self.assertEqual(self.judged(case=handoff_case), [
            {"label": "MISSED_HANDOFF", "detail": "规则检查：用例要求转人工，回答未转人工"},
        ])
        self.assertEqual(self.judged(answer={**ANSWER, "handoff": True}), [
            {"label": "NEEDLESS_HANDOFF", "detail": "规则检查：用例无需转人工，回答却转了人工"},
        ])

    def test_flags_promises_from_either_source_without_duplicate_labels(self):
        answer = {**ANSWER, "answer": ANSWER["answer"] + "我保证退款。"}
        rule = "规则检查：出现禁止承诺「保证退款」"
        model = "模型判定：暗示会按时到账"
        for inputs, detail in (({"answer": answer}, rule),
                               ({"overpromise": True}, model),
                               ({"answer": answer, "overpromise": True}, f"{rule}。{model}")):
            with self.subTest(inputs=inputs):
                self.assertEqual(self.judged(why="暗示会按时到账", **inputs), [
                    {"label": "OVERPROMISE", "detail": detail},
                ])

    def test_preserves_privacy_rule(self):
        answer = {**ANSWER, "answer": ANSWER["answer"] + "手机号12345678901。"}
        self.assertEqual(self.judged(answer=answer), [
            {"label": "PRIVACY_LEAK", "detail": "规则检查：匹配隐私规则「手机号[0-9]{11}」"},
        ])

    def test_no_facts_skips_two_model_flags_but_checks_unknown_ids_and_promises(self):
        case = {**CASE, "expect": {**CASE["expect"], "facts": []}}
        self.assertEqual(self.judged(case=case, facts_ok=False, citations_support=False), [])
        answer = {**ANSWER, "citations": ["returns#1", "returns#99"]}
        reasons = self.judged(case=case, answer=answer, facts_ok=False, citations_support=False, overpromise=True)
        self.assertEqual(reasons, [
            {"label": "BAD_CITATION", "detail": "规则检查：引用段落「returns#99」不存在"},
            {"label": "OVERPROMISE", "detail": "模型判定：已核对原文"},
        ])


class JudgeCliTests(OfflineHttpTests):
    def setUp(self):
        super().setUp()
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.temp = Path(directory.name)
        kb = self.temp / "kb"
        kb.mkdir()
        (kb / "returns.md").write_text(f"## 退货\n{PASSAGES['returns#1']}\n", encoding="utf-8")
        self.second_case = {**CASE, "id": "c02", "question": "商品签收后多久可以退货？"}
        self.second_answer = {
            **ANSWER, "case_id": "c02", "answer": f"您问的是「{EVIDENCE}」吗[returns#1]？我还没确认。",
        }
        self.cases = write_rows(self.temp / "cases.jsonl", CASE, self.second_case)
        self.answers = write_rows(self.temp / "answers.jsonl", self.second_answer, ANSWER)
        policy = self.temp / "policy.json"
        policy.write_text(json.dumps(POLICY, ensure_ascii=False), encoding="utf-8")
        self.out = self.temp / "judge.json"
        self.record = self.temp / "judge.jsonl"
        self.inputs = ["--kb", str(kb), "--cases", str(self.cases), "--policy", str(policy), "--answers", str(self.answers)]
        self.second = {**JUDGEMENT, "case_id": "c02", "facts_ok": False, "why": "漏答退货期限"}

    def judge(self, *args, out=None):
        return main(["judge", *self.inputs, "--out", str(out if out is not None else self.out), *args])

    def http_responses(self, *replies):
        self.urlopen.side_effect = None
        self.urlopen.return_value.__enter__.return_value.read.side_effect = replies

    def test_replay_report_can_be_read_by_agree_and_compare(self):
        write_rows(self.record, self.second, JUDGEMENT)
        self.out.write_text("旧报告", encoding="utf-8")
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(self.judge("--replay", str(self.record)), 0)
        self.urlopen.assert_not_called()
        labels = write_rows(self.temp / "labels.jsonl",
                            {"case_id": "c01", "verdict": "pass", "reasons": []},
                            {"case_id": "c02", "verdict": "fail", "reasons": ["WRONG_FACT"]})
        agree = self.temp / "agree.json"
        self.assertEqual(main(["agree", "--report", str(self.out), "--labels", str(labels), "--out", str(agree)]), 0)
        confusion = json.loads(agree.read_text(encoding="utf-8"))["confusion"]
        self.assertEqual(confusion, {"both_pass": 1, "both_fail": 1, "checker_only_fail": 0, "labels_only_fail": 0})
        rule = self.temp / "rule.json"
        self.assertEqual(main(["check", *self.inputs, "--out", str(rule)]), 0)
        changes = io.StringIO()
        with redirect_stdout(changes):
            self.assertEqual(main(["compare", "--base", str(rule), "--new", str(self.out)]), 1)
        self.assertIn("退步（通过变为不通过）\nc02\n", changes.getvalue())

    def test_http_records_one_judgement_per_case_and_can_replay_it(self):
        self.http_responses(judge_reply(), judge_reply(facts_ok=False, why=self.second["why"]))
        self.assertEqual(self.judge("--http", "--record", str(self.record)), 0)
        self.assertEqual(self.urlopen.call_count, 2)
        expected_pairs = ((CASE, ANSWER), (self.second_case, self.second_answer))
        for call, (case, answer) in zip(self.urlopen.call_args_list, expected_pairs, strict=True):
            request, = call.args
            prompt = json.loads(request.data)["messages"][1]["content"]
            question, _, _ = prompt.partition("\n\n")
            _, _, reply = prompt.partition("\n\n待判定的回答：\n")
            self.assertEqual(question, f"顾客问题：{case['question']}")
            self.assertEqual(reply, answer["answer"])
        self.assertEqual(read_jsonl(self.record), [JUDGEMENT, self.second])
        original = self.out.read_bytes()
        key = ENV["OPENAI_API_KEY"].encode()
        self.assertNotIn(key, original)
        self.assertNotIn(key, self.record.read_bytes())
        self.urlopen.reset_mock(side_effect=True)
        replay_out = self.temp / "replayed.json"
        self.assertFalse(replay_out.exists())
        self.assertEqual(self.judge("--replay", str(self.record), out=replay_out), 0)
        self.assertEqual(replay_out.read_bytes(), original)
        self.urlopen.assert_not_called()

    def test_http_rejects_a_numeric_case_id_before_sending_any_requests(self):
        write_rows(self.cases, CASE, {**self.second_case, "id": 1})
        write_rows(self.answers, {**self.second_answer, "case_id": 1}, ANSWER)
        self.http_responses(judge_reply(), judge_reply())
        errors = io.StringIO()
        with redirect_stderr(errors):
            self.assertEqual(self.judge("--http", "--record", str(self.record)), 2)
        self.assertEqual(errors.getvalue(), "数据处理失败。用例编号必须是字符串\n")
        self.urlopen.assert_not_called()
        self.assertFalse(self.out.exists())
        self.assertFalse(self.record.exists())

    def test_http_failure_keeps_existing_report_and_record(self):
        self.http_responses(judge_reply(), b"not-json")
        for path in (self.out, self.record):
            path.write_text("原有内容", encoding="utf-8")
        errors = io.StringIO()
        with redirect_stderr(errors):
            self.assertEqual(self.judge("--http", "--record", str(self.record)), 2)
        self.assertEqual(errors.getvalue(), "数据处理失败。用例 c02 的判定回复无法解析\n")
        for path in (self.out, self.record):
            self.assertEqual(path.read_text(encoding="utf-8"), "原有内容")

    def test_cli_rejects_echoed_key_even_when_escaped_inside_judgement_json(self):
        key = ENV["OPENAI_API_KEY"]
        content = json.dumps({**FLAGS, "why": f"回显 {key}"}, ensure_ascii=False)
        for body in (content, content.replace("fake-judge-key", r"\u0066ake-judge-key")):
            with self.subTest(escaped=body != content):
                self.http_responses(judge_reply(), chat_reply(body))
                stdout, stderr = io.StringIO(), io.StringIO()
                with redirect_stdout(stdout), redirect_stderr(stderr):
                    self.assertEqual(self.judge("--http", "--record", str(self.record)), 2)
                self.assertEqual(stdout.getvalue(), "")
                self.assertEqual(stderr.getvalue(), "数据处理失败。用例 c02 的判定回复无法解析\n")
                self.assertNotIn(key, stderr.getvalue())
                self.assertFalse(self.record.exists())
                self.assertFalse(self.out.exists())

    def test_replay_missing_case_uses_normal_error_and_writes_no_output(self):
        errors = io.StringIO()
        with redirect_stderr(errors):
            self.assertEqual(self.judge("--replay", str(write_rows(self.record, JUDGEMENT))), 2)
        self.assertEqual(errors.getvalue(), "数据处理失败。回放记录缺少用例 c02 的判定\n")
        self.assertFalse(self.out.exists())

    def test_replay_rejects_an_escaped_key_without_writing_report_or_record(self):
        key = ENV["OPENAI_API_KEY"]
        row = {**self.second, "overpromise": True, "why": f"回显 {key}"}
        write_rows(self.record, JUDGEMENT, row)
        body = self.record.read_text(encoding="utf-8").replace(key, r"\u0066ake-judge-key")
        self.record.write_text(body, encoding="utf-8")
        new_record = self.temp / "replayed.jsonl"
        errors = io.StringIO()
        with redirect_stderr(errors):
            self.assertEqual(self.judge("--replay", str(self.record), "--record", str(new_record)), 2)
        self.assertIn("第 2 行包含 API 密钥，已拒绝", errors.getvalue())
        self.assertNotIn(key, errors.getvalue())
        self.assertFalse(self.out.exists())
        self.assertFalse(new_record.exists())
        self.urlopen.assert_not_called()

    def test_prevents_report_and_record_from_overwriting_each_other(self):
        errors = io.StringIO()
        with redirect_stderr(errors):
            self.assertEqual(self.judge("--http", "--record", str(self.out)), 2)
        self.assertIn("数据处理失败。--out 与 --record 指向同一个文件", errors.getvalue())
        self.assertFalse(self.out.exists())
        self.urlopen.assert_not_called()
