"""Command-line interface for answercheck."""

import argparse
import json
import re
import sys
from pathlib import Path

from .bots import run_bot
from .checks import validate_data
from .judge import HttpJudge, ReplayJudge
from .kb import load_kb, load_synonyms
from .models import HttpChatModel, Model, ReplayModel
from .report import agreement, build_judged_report, build_report, compare_reports, index_report_answers


def _read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path):
    rows = []
    with path.open(encoding="utf-8") as source:
        for number, line in enumerate(source, 1):
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as error:
                raise ValueError(f"{path} 第 {number} 行无法读取为 JSON") from error
    return rows


def _write_json(value, path):
    text = json.dumps(value, ensure_ascii=False, indent=2) + "\n"
    if path is None:
        print(text, end="")
    else:
        path.write_text(text, encoding="utf-8")


def _write_jsonl(rows, path):
    text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
    path.write_text(text, encoding="utf-8")


def _validate(args):
    passages = load_kb(args.kb)
    cases = _read_jsonl(args.cases)
    answers = _read_jsonl(args.answers) if args.answers is not None else None
    errors = validate_data(passages, cases, answers)
    if errors:
        print(*errors, sep="\n", file=sys.stderr)
        return 2
    print("数据检查通过")
    return 0


def _check(args):
    passages = load_kb(args.kb)
    cases = _read_jsonl(args.cases)
    answers = _read_jsonl(args.answers)
    policy = _read_json(args.policy)
    try:
        overwrites_policy = args.out.samefile(args.policy)
    except FileNotFoundError:
        overwrites_policy = False
    if overwrites_policy:
        raise ValueError("--out 与 --policy 指向同一个文件")
    bot = args.answers.name.removesuffix(".jsonl")
    synonyms = load_synonyms(args.kb)
    _write_json(build_report(bot, cases, answers, passages, policy, synonyms), args.out)
    return 0


def _same_path(left, right):
    try:
        return left.samefile(right)
    except FileNotFoundError:
        return left.resolve() == right.resolve()


def _judge(args):
    inputs = (args.cases, args.policy, args.answers, args.replay)
    if any(_same_path(output, source)
           for output in (args.out, args.record) if output is not None
           for source in inputs if source is not None):
        raise ValueError("输出文件与输入文件指向同一个位置")
    if args.record is not None and _same_path(args.out, args.record):
        raise ValueError("--out 与 --record 指向同一个文件")

    passages = load_kb(args.kb)
    cases = _read_jsonl(args.cases)
    answers = _read_jsonl(args.answers)
    policy = _read_json(args.policy)
    synonyms = load_synonyms(args.kb)
    try:
        if any(not isinstance(case["id"], str) for case in cases):
            raise ValueError("用例编号必须是字符串")
        answers_by_id = index_report_answers(cases, answers, passages)
        for case in cases:
            case_id = case["id"]
            if case_id not in answers_by_id:
                raise ValueError(f"用例 {case_id} 缺少回答")
            citations = answers_by_id[case_id]["citations"]
            if not isinstance(citations, list) or not all(isinstance(item, str) for item in citations):
                raise ValueError(f"用例 {case_id} 的 citations 必须是字符串列表")

        adapter = HttpJudge() if args.http else ReplayJudge(args.replay)
        judgements = [adapter.judge(case, answers_by_id[case["id"]], passages) for case in cases]
        bot = args.answers.name.removesuffix(".jsonl")
        report = build_judged_report(bot, cases, answers, passages, policy, synonyms, judgements)
    except (AttributeError, TypeError, re.error):
        raise ValueError("用例、回答或规则文件的格式无效") from None

    _write_json(report, args.out)
    if args.record is not None:
        _write_jsonl(judgements, args.record)
    return 0


def _agree(args):
    _write_json(agreement(_read_json(args.report), _read_jsonl(args.labels)), args.out)
    return 0


def _compare(args):
    regressions, fixes = compare_reports(_read_json(args.base), _read_json(args.new))
    print("退步（通过变为不通过）", *(regressions or ["无"]), sep="\n")
    print("修好（不通过变为通过）", *(fixes or ["无"]), sep="\n")
    return 1 if regressions else 0


def _run_bot(args):
    if args.bot == "replay":
        if args.recording is None:
            raise ValueError("使用 replay 需要指定 --recording FILE")
        model: Model | None = ReplayModel(args.recording)
    else:
        if args.recording is not None:
            raise ValueError("--recording 仅用于 replay")
        model = HttpChatModel() if args.bot == "http" else None

    cases = _read_jsonl(args.cases)
    passages = load_kb(args.kb)
    if model is None:
        answers = run_bot(args.bot, cases, passages)
    else:
        answers = (model.answer(case, passages) for case in cases)
    _write_jsonl(answers, args.out)
    return 0


def _add_case_inputs(command):
    command.add_argument("--kb", required=True, type=Path)
    command.add_argument("--cases", required=True, type=Path)


def _add_report_inputs(command):
    _add_case_inputs(command)
    command.add_argument("--policy", required=True, type=Path)
    command.add_argument("--answers", required=True, type=Path)
    command.add_argument("--out", required=True, type=Path)


def main(argv=None):
    parser = argparse.ArgumentParser(description="青柚家电客服回答质检")
    commands = parser.add_subparsers(dest="command", required=True)

    validate = commands.add_parser("validate", help="检查用例和回答数据")
    _add_case_inputs(validate)
    validate.add_argument("--answers", type=Path)
    validate.set_defaults(run=_validate)

    check = commands.add_parser("check", help="按规则检查回答")
    _add_report_inputs(check)
    check.set_defaults(run=_check)

    judge = commands.add_parser("judge", help="按回答含义判定或离线回放判定")
    _add_report_inputs(judge)
    judge_source = judge.add_mutually_exclusive_group(required=True)
    judge_source.add_argument("--http", action="store_true")
    judge_source.add_argument("--replay", type=Path)
    judge.add_argument("--record", type=Path)
    judge.set_defaults(run=_judge)

    agree = commands.add_parser("agree", help="比较质检和独立标注")
    agree.add_argument("--report", required=True, type=Path)
    agree.add_argument("--labels", required=True, type=Path)
    agree.add_argument("--out", type=Path)
    agree.set_defaults(run=_agree)

    compare = commands.add_parser("compare", help="找出退步和修好的用例")
    compare.add_argument("--base", required=True, type=Path)
    compare.add_argument("--new", required=True, type=Path)
    compare.set_defaults(run=_compare)

    generate = commands.add_parser("run-bot", help="生成或回放回答")
    generate.add_argument("--bot", required=True, choices=("naive", "careful", "replay", "http"))
    _add_case_inputs(generate)
    generate.add_argument("--recording", type=Path)
    generate.add_argument("--out", required=True, type=Path)
    generate.set_defaults(run=_run_bot)

    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except (OSError, ValueError, KeyError) as error:
        print(f"数据处理失败。{error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
