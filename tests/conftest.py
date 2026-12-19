"""pytest 公共夹具：隔离日志数据库 + 离线模式。"""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _isolate_journal(tmp_path, monkeypatch):
    """所有测试都把决策日志写到临时目录，绝不碰 ~/.alphalith。"""
    monkeypatch.setenv("ALPHALITH_DB_PATH", str(tmp_path / "journal.db"))
    monkeypatch.setenv("ALPHALITH_WEBHOOK_DB_PATH", str(tmp_path / "webhook.db"))
    yield


@pytest.fixture
def offline(monkeypatch):
    """强制离线：行情走 fallback、不抓新闻/基本面、LLM 走 StubLLM。

    通过 patch data._fetch_quote 让 load_market_data 的 quote.source == "fallback"，
    其余外部抓取分支（新闻/雪球/Reddit/基本面/资金流）都会自动跳过。
    """
    from alphalith import data

    def _fake_fetch(symbol: str, market):
        return data._fallback_quote(symbol, market)

    monkeypatch.setattr(data, "_fetch_quote", _fake_fetch)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("VOLCANO_API_KEY", raising=False)
    return data
