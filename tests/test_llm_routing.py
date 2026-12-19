"""llm.py 路由测试：DeepSeek / 火山引擎实际调用路径（假 urlopen，全程离线）。

覆盖：请求构造、system prompt、usage 累计/估算、截断 JSON 修复、可重试错误重试、
失败降级文案、_read_response IncompleteRead 恢复、get_llm 优先级。
"""
from __future__ import annotations

import json
from http.client import IncompleteRead

import pytest

from alphalith import llm as llm_mod
from alphalith.llm import _read_response, _try_deepseek, _try_volcano, get_llm


@pytest.fixture(autouse=True)
def _clear_llm_env(monkeypatch):
    for k in ("DEEPSEEK_API_KEY", "VOLCANO_API_KEY", "VOLCANO_BASE_URL", "VOLCANO_MODEL"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr("time.sleep", lambda _s: None)
    yield


class FakeResp:
    def __init__(self, body=b"", err=None):
        self._body = body
        self._err = err

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        if self._err:
            raise self._err
        return self._body


def _ok_body(content: str = "立场：看多", usage: dict | None = None) -> bytes:
    payload = {"choices": [{"message": {"content": content}}]}
    if usage is not None:
        payload["usage"] = usage
    return json.dumps(payload, ensure_ascii=False).encode("utf-8")


class Recorder:
    """按顺序返回预设结果（异常或 FakeResp），并记录所有请求。"""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.requests = []

    def __call__(self, req, timeout=60):
        self.requests.append((req, timeout))
        out = self.outputs.pop(0) if self.outputs else FakeResp(_ok_body())
        if isinstance(out, BaseException):
            raise out
        return out


# ---------------- _read_response ----------------


def test_read_response_returns_body():
    assert _read_response(FakeResp(b"abc")) == b"abc"


def test_read_response_recovers_incomplete_read_partial():
    err = IncompleteRead(b"partial-bytes", 100)
    assert _read_response(FakeResp(err=err)) == b"partial-bytes"


def test_read_response_reraises_incomplete_read_without_partial():
    err = IncompleteRead(b"", 100)
    with pytest.raises(IncompleteRead):
        _read_response(FakeResp(err=err))


# ---------------- DeepSeek ----------------


def test_try_deepseek_none_without_key():
    assert _try_deepseek() is None


def test_deepseek_chat_success_with_usage(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    rec = Recorder([FakeResp(_ok_body(
        content="立场：看多\n置信度：0.8",
        usage={"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19},
    ))])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_deepseek()
    assert llm is not None and llm.name == "deepseek"
    reply = llm.chat("分析 600519", system="你是首席分析师")
    assert reply == "立场：看多\n置信度：0.8"
    assert llm.usage.calls == 1
    assert llm.usage.prompt_tokens == 12
    assert llm.usage.completion_tokens == 7
    assert llm.usage.total_tokens == 19
    assert llm.usage.estimated is False

    req, timeout = rec.requests[0]
    assert req.full_url == "https://api.deepseek.com/chat/completions"
    assert req.get_method() == "POST"
    assert req.get_header("Authorization") == "Bearer sk-ds"
    assert req.get_header("Content-type") == "application/json"
    assert timeout == 60
    body = json.loads(req.data.decode("utf-8"))
    assert body["model"] == "deepseek-chat"
    assert body["temperature"] == 0.0
    assert body["messages"] == [
        {"role": "system", "content": "你是首席分析师"},
        {"role": "user", "content": "分析 600519"},
    ]


def test_deepseek_chat_no_system_prompt_omits_system_message(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    rec = Recorder([FakeResp(_ok_body(content="ok", usage={"prompt_tokens": 1, "completion_tokens": 1}))])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_deepseek()
    assert llm.chat("only user") == "ok"
    body = json.loads(rec.requests[0][0].data.decode("utf-8"))
    assert body["messages"] == [{"role": "user", "content": "only user"}]


def test_deepseek_chat_estimates_usage_when_missing(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    rec = Recorder([FakeResp(_ok_body(content="这是一段中文回答", usage=None))])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_deepseek()
    llm.chat("中文提示", system="系统性指令")
    assert llm.usage.calls == 1
    assert llm.usage.estimated is True
    assert llm.usage.prompt_tokens > 0
    assert llm.usage.completion_tokens > 0


def test_deepseek_retries_on_retryable_error_then_succeeds(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    sleeps = []
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))
    rec = Recorder([
        ConnectionResetError("reset"),
        FakeResp(_ok_body(content="恢复成功", usage={"prompt_tokens": 2, "completion_tokens": 3})),
    ])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_deepseek()
    assert llm.chat("q") == "恢复成功"
    assert len(rec.requests) == 2
    assert sleeps == [1.0]
    assert llm.usage.calls == 1
    assert llm.usage.prompt_tokens == 2


def test_deepseek_gives_up_after_max_retries(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    rec = Recorder([TimeoutError("t1"), TimeoutError("t2")])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_deepseek()
    reply = llm.chat("q")
    assert len(rec.requests) == 2
    assert "LLM 调用失败(TimeoutError)" in reply
    assert "已降级" in reply
    assert llm.usage.calls == 1


@pytest.mark.parametrize("outcome,err_name", [
    (OSError("boom"), None),  # OSError 走通用 Exception 分支
])
def test_deepseek_non_retryable_exception_degrades_immediately(monkeypatch, outcome, err_name):
    import urllib.error
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    rec = Recorder([urllib.error.URLError("net down")])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_deepseek()
    reply = llm.chat("q")
    assert len(rec.requests) == 1  # URLError 不重试
    assert "LLM 调用失败(URLError)" in reply
    assert llm.usage.calls == 1


def test_deepseek_bad_json_degrades(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    rec = Recorder([FakeResp(b"not json at all")])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_deepseek()
    reply = llm.chat("q")
    assert len(rec.requests) == 1
    assert "LLM 调用失败" in reply


def test_deepseek_missing_choices_key_degrades(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    rec = Recorder([FakeResp(b'{"usage": {}}')])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_deepseek()
    reply = llm.chat("q")
    assert "LLM 调用失败(KeyError)" in reply


def test_deepseek_truncated_json_is_repaired(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    broken = (
        '{"choices":[{"message":{"content":"截断内容"}}],"usage":{"prompt_tokens":33'
    ).encode("utf-8")
    rec = Recorder([FakeResp(broken)])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_deepseek()
    assert llm.chat("q") == "截断内容"
    assert llm.usage.prompt_tokens == 33
    assert llm.usage.estimated is False


def test_deepseek_null_content_becomes_empty(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    body = json.dumps({"choices": [{"message": {"content": None}}]}).encode("utf-8")
    rec = Recorder([FakeResp(body)])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_deepseek()
    assert llm.chat("q") == ""
    assert llm.usage.calls == 1
    assert llm.usage.estimated is True


# ---------------- 火山引擎 ----------------


def test_try_volcano_none_without_key():
    assert _try_volcano() is None


def test_volcano_default_model_and_base_url(monkeypatch):
    monkeypatch.setenv("VOLCANO_API_KEY", "vk-test")
    rec = Recorder([FakeResp(_ok_body(content="火山回答", usage={"prompt_tokens": 5, "completion_tokens": 4}))])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_volcano()
    assert llm is not None and llm.name == "volcano"
    assert llm.chat("hi", system="sys") == "火山回答"
    req, timeout = rec.requests[0]
    assert req.full_url == "https://ark.cn-beijing.volces.com/api/v3/chat/completions"
    assert req.get_header("Authorization") == "Bearer vk-test"
    assert timeout == 60
    body = json.loads(req.data.decode("utf-8"))
    assert body["model"] == "deepseek-v3-0324"
    assert body["messages"][0] == {"role": "system", "content": "sys"}
    assert body["messages"][1] == {"role": "user", "content": "hi"}
    assert llm.usage.calls == 1
    assert llm.usage.prompt_tokens == 5
    assert llm.usage.completion_tokens == 4
    assert llm.usage.estimated is False


def test_volcano_custom_base_url_model_and_trailing_slash(monkeypatch):
    monkeypatch.setenv("VOLCANO_API_KEY", "vk-test")
    monkeypatch.setenv("VOLCANO_BASE_URL", "https://ark.example.com/api/v3///")
    monkeypatch.setenv("VOLCANO_MODEL", "ep-20250101-abc")
    rec = Recorder([FakeResp(_ok_body())])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_volcano()
    assert llm is not None
    llm.chat("q")
    req = rec.requests[0][0]
    assert req.full_url == "https://ark.example.com/api/v3/chat/completions"
    body = json.loads(req.data.decode("utf-8"))
    assert body["model"] == "ep-20250101-abc"


def test_volcano_estimates_usage_when_missing(monkeypatch):
    monkeypatch.setenv("VOLCANO_API_KEY", "vk-test")
    rec = Recorder([FakeResp(_ok_body(content="中文回复内容", usage=None))])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_volcano()
    llm.chat("提示词")
    assert llm.usage.calls == 1
    assert llm.usage.estimated is True
    assert llm.usage.prompt_tokens + llm.usage.completion_tokens > 0


def test_volcano_retry_then_degrade(monkeypatch):
    monkeypatch.setenv("VOLCANO_API_KEY", "vk-test")
    rec = Recorder([IncompleteRead(b"", 10), IncompleteRead(b"", 10)])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_volcano()
    reply = llm.chat("q")
    assert len(rec.requests) == 2
    assert "LLM 调用失败(IncompleteRead)" in reply
    assert llm.usage.calls == 1


def test_volcano_bad_json_with_repair_fallback(monkeypatch):
    monkeypatch.setenv("VOLCANO_API_KEY", "vk-test")
    broken = b'garbage "content": "regex rescued" tail-cut'
    rec = Recorder([FakeResp(broken)])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_volcano()
    assert llm.chat("q") == "regex rescued"
    # 正则救援没有 usage 字段
    assert llm.usage.estimated is True


def test_volcano_urlerror_degrades(monkeypatch):
    import urllib.error
    monkeypatch.setenv("VOLCANO_API_KEY", "vk-test")
    rec = Recorder([urllib.error.URLError("down")])
    monkeypatch.setattr("urllib.request.urlopen", rec)

    llm = _try_volcano()
    reply = llm.chat("q")
    assert len(rec.requests) == 1
    assert "LLM 调用失败(URLError)" in reply


# ---------------- get_llm 路由 ----------------


def test_get_llm_volcano_when_only_volcano_key(monkeypatch):
    monkeypatch.setenv("VOLCANO_API_KEY", "vk-only")
    llm = get_llm()
    assert llm.name == "volcano"


def test_get_llm_prefers_deepseek_when_both_keys(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds")
    monkeypatch.setenv("VOLCANO_API_KEY", "vk")
    llm = get_llm()
    assert llm.name == "deepseek"
    assert getattr(llm_mod, "StubLLM") is not None
