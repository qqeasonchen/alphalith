"""llm.py 离线测试：降级链、StubLLM、token 估算、截断 JSON 修复。"""
import json

import pytest

from alphalith.llm import (
    StubLLM,
    Usage,
    _estimate_tokens,
    _parse_truncated_json,
    get_llm,
)


def test_estimate_tokens():
    assert _estimate_tokens("") == 0
    assert _estimate_tokens("hello") >= 1
    cn = _estimate_tokens("你好世界")
    en = _estimate_tokens("hello world")
    assert cn > 0 and en > 0
    assert cn >= en  # 中文按 1.5 token/字 估算


def test_usage_total_tokens():
    u = Usage(prompt_tokens=10, completion_tokens=5)
    assert u.total_tokens == 15


def test_stub_llm_counts_usage():
    llm = StubLLM()
    reply = llm.chat("金叉 上行 正面", system="你是分析师")
    assert "立场：" in reply
    assert llm.usage.calls == 1
    assert llm.usage.prompt_tokens > 0
    assert llm.usage.completion_tokens > 0
    assert llm.usage.estimated is True
    llm.chat("跌停 下行 负面")
    assert llm.usage.calls == 2


def test_get_llm_falls_back_to_stub(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("VOLCANO_API_KEY", raising=False)
    llm = get_llm()
    assert isinstance(llm, StubLLM)


def test_get_llm_prefers_deepseek_when_key_present(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test")
    monkeypatch.delenv("VOLCANO_API_KEY", raising=False)
    llm = get_llm()
    assert llm.name == "deepseek"
    assert llm.usage.calls == 0


def test_parse_truncated_json_repairs_open_braces():
    # 模拟被截断在嵌套对象中间的响应
    broken = (
        '{"choices":[{"message":{"content":"测试内容"}}],"usage":{"prompt_tokens":3'
    )
    repaired = _parse_truncated_json(broken)
    assert repaired is not None
    assert repaired["choices"][0]["message"]["content"] == "测试内容"


def test_parse_truncated_json_regex_fallback():
    text = '...garbage... "content": "line1\\nline2" ...tail-cut'
    got = _parse_truncated_json(text)
    assert got is not None
    assert "line1" in got["choices"][0]["message"]["content"]


def test_parse_truncated_json_returns_none_on_garbage():
    assert _parse_truncated_json("not json at all") is None


def test_parse_truncated_json_valid_json_passthrough():
    ok = json.dumps({"choices": [{"message": {"content": "ok"}}]})
    assert _parse_truncated_json(ok)["choices"][0]["message"]["content"] == "ok"
