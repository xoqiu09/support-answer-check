"""Answer adapters for deterministic bots, recordings, and chat completions."""

import json
import logging
import os
from pathlib import Path
from typing import Mapping, Protocol, TypedDict
from urllib.request import Request, urlopen

from .bots import run_bot
from .checks import INLINE_CITATION, valid_retrieved


class _RequiredAnswer(TypedDict):
    case_id: str
    answer: str
    citations: list[str]
    handoff: bool


class Answer(_RequiredAnswer, total=False):
    retrieved: list[str]


class Model(Protocol):
    def answer(self, case: dict, passages: Mapping[str, str]) -> Answer:
        ...


class FakeModel:
    def __init__(self, bot):
        self.bot = bot

    def answer(self, case, passages):
        return next(run_bot(self.bot, (case,), passages))


class ReplayModel:
    def __init__(self, recording):
        self._answers = {}
        with Path(recording).open(encoding="utf-8") as source:
            for number, line in enumerate(source, 1):
                location = f"回放文件 {recording} 第 {number} 行"
                try:
                    answer = json.loads(line)
                except json.JSONDecodeError as error:
                    raise ValueError(f"{location}无法读取为 JSON") from error
                if not _is_answer(answer):
                    raise ValueError(f"{location}不符合回答格式")
                case_id = answer["case_id"]
                if case_id in self._answers:
                    raise ValueError(f"{location}的用例 {case_id} 重复")
                self._answers[case_id] = answer

    def answer(self, case, passages):
        case_id = case["id"]
        if case_id not in self._answers:
            raise ValueError(f"回放记录缺少用例 {case_id} 的回答")
        answer = self._answers[case_id]
        replayed = {**answer, "citations": answer["citations"].copy()}
        if "retrieved" in answer:
            replayed["retrieved"] = answer["retrieved"].copy()
        return replayed


def _is_answer(row):
    return (
        isinstance(row, dict)
        and Answer.__required_keys__ <= row.keys() <= Answer.__annotations__.keys()
        and isinstance(row["case_id"], str)
        and isinstance(row["answer"], str)
        and isinstance(row["citations"], list)
        and all(isinstance(citation, str) for citation in row["citations"])
        and isinstance(row["handoff"], bool)
        and valid_retrieved(row)
    )


_HTTP_ENV = ("OPENAI_BASE_URL", "OPENAI_MODEL", "OPENAI_API_KEY")
_HANDOFF_MARKER = "[转人工]"
_NO_HANDOFF_MARKER = "[无需转人工]"
_SYSTEM_PROMPT = (
    "你是青柚家电客服。请根据提供的知识库段落回答顾客问题。"
    "每个段落前的方括号里是它的编号。引用段落时，把这个编号连同方括号原样写在相关说法后面，"
    "例如段落前写着 [warranty#1]，就写 [warranty#1]。不要改写编号，也不要编造编号。"
    "能根据段落回答时不要转人工。"
    "只有段落里没有能回答的内容，或段落明确要求由人工处理时，才转人工。"
    f"答复最后另起一行写出你的决定，这一行只写 {_HANDOFF_MARKER} 或 {_NO_HANDOFF_MARKER}。"
)
_LOGGER = logging.getLogger(__name__)


def _post(request):
    with urlopen(request, timeout=30) as response:
        return response.read()


def _parse_reply(reply, case_id, passages, api_key):
    try:
        choice = json.loads(reply)["choices"][0]
        content = choice["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        raise ValueError(f"用例 {case_id} 的模型回复无法解析，缺少有效的聊天回复") from None
    if choice.get("finish_reason") == "length":
        raise ValueError(f"用例 {case_id} 的模型回答被截断")
    if not isinstance(content, str):
        content = ""
    if api_key in content:
        raise ValueError(f"用例 {case_id} 的模型回复包含 API 密钥，已拒绝")

    content = content.strip()
    body, _, last_line = content.rpartition("\n")
    handoff = last_line.strip() == _HANDOFF_MARKER
    if handoff or last_line.strip() == _NO_HANDOFF_MARKER:
        content = body
    if not any(char.isalnum() for char in INLINE_CITATION.sub("", content)):
        raise ValueError(f"用例 {case_id} 的模型回复无法解析，没有可用的答复正文")

    citations = []

    def collect_citation(match):
        passage_id = match[1]
        if passage_id not in citations:
            citations.append(passage_id)
        if passage_id not in passages:
            _LOGGER.warning("BAD_CITATION 用例 %s 引用了不存在的段落 %r，已从正文移除", case_id, passage_id)
            return ""
        return match[0]

    answer = INLINE_CITATION.sub(collect_citation, content).strip()
    return {"case_id": case_id, "answer": answer, "citations": citations, "handoff": handoff}


class _HttpChatClient:
    """The transport takes a urllib Request and returns the response body."""

    def __init__(self, transport=_post):
        settings = {name: os.environ.get(name, "").strip() for name in _HTTP_ENV}
        missing = [name for name, value in settings.items() if not value]
        if missing:
            raise ValueError(f"使用 http 需要设置环境变量：{', '.join(missing)}")
        self._url = settings["OPENAI_BASE_URL"].rstrip("/") + "/chat/completions"
        self._model = settings["OPENAI_MODEL"]
        self._key = settings["OPENAI_API_KEY"]
        self._transport = transport

    def _complete(self, system, prompt, failure):
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            # Evaluation runs should be repeatable.
            "temperature": 0,
        }
        try:
            request = Request(
                self._url,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            request.add_unredirected_header("Authorization", f"Bearer {self._key}")
            return self._transport(request)
        except Exception:
            # Request and transport exceptions can contain the authorization header.
            raise ValueError(failure) from None


class HttpChatModel(_HttpChatClient):
    def answer(self, case, passages):
        numbered = "\n\n".join(f"[{passage_id}]\n{text}" for passage_id, text in passages.items())
        prompt = f"顾客问题：{case['question']}\n\n知识库段落：\n{numbered}"
        reply = self._complete(_SYSTEM_PROMPT, prompt, f"用例 {case['id']} 的模型请求失败")
        return _parse_reply(reply, case["id"], passages, self._key)
