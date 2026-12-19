"""journal.py 边界路径 + backtest.llm_decide_factory 离线测试。"""
from __future__ import annotations

import sqlite3

import pytest

import alphalith.backtest as bt
from alphalith import journal
from alphalith.data import Bar
from alphalith.market import Market
from alphalith.schema import Decision


def _bars(n: int = 12) -> list[Bar]:
    out = []
    for i in range(n):
        close = 100.0 + i
        out.append(Bar(date=f"2026-01-{i + 1:02d}", open=close - 0.5,
                       high=close + 1, low=close - 1, close=close,
                       volume=1_000_000 + i))
    return out


# ---------------- journal ----------------


def test_journal_db_path_default_and_expanduser(monkeypatch):
    monkeypatch.delenv("ALPHALITH_DB_PATH", raising=False)
    p = journal.db_path()
    assert p.endswith("/.alphalith/journal.db")
    assert p == str(journal._db_path())
    monkeypatch.setenv("ALPHALITH_DB_PATH", "~/some-journal.db")
    assert journal.db_path() == str(journal._db_path())
    assert "~" not in journal.db_path()  # expanduser 生效


def test_journal_migrates_old_table_without_notes_column(tmp_path):
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute(
        """
        CREATE TABLE decisions (
            id TEXT PRIMARY KEY, ts TEXT NOT NULL, symbol TEXT NOT NULL,
            market TEXT NOT NULL, action TEXT NOT NULL, confidence REAL NOT NULL,
            entry_price REAL NOT NULL, shares INTEGER NOT NULL, llm TEXT,
            data_source TEXT, llm_total_tokens INTEGER, payload_json TEXT NOT NULL
        )
        """
    )
    conn.execute(
        "INSERT INTO decisions VALUES ('old-1','2026-01-01','600519.SS','a_stock',"
        "'hold',0.5,1500,0,'stub','fallback',10,'{}')"
    )
    conn.commit()
    conn.close()
    p = journal._db_path()
    assert p.name == "journal.db"
    p.write_bytes(db.read_bytes())

    rows = journal.history()
    assert len(rows) == 1 and rows[0]["id"] == "old-1"
    assert rows[0]["notes"] is None
    conn = sqlite3.connect(p)
    cols = [r[1] for r in conn.execute("PRAGMA table_info(decisions)")]
    conn.close()
    assert "notes" in cols


def test_journal_save_failure_is_silent(monkeypatch):
    def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(journal, "_connect", boom)
    journal.save(object())  # 不抛异常
    assert journal.history() == []
    assert journal.review() == {"error": "db down"}


def test_journal_save_and_history_with_real_decision():
    d = Decision(
        id="T-1", symbol="600519.SS", market=Market.A_STOCK, currency="CNY",
        action="buy", confidence=0.8, suggested_shares=100, entry_price=1500.0,
        reasoning="理由",
        extra={"llm": "stub", "data_source": "fallback", "llm_total_tokens": 123},
    )
    journal.save(d)
    rows = journal.history(symbol="600519.SS", limit=1)
    assert len(rows) == 1
    assert rows[0]["id"] == "T-1"
    assert rows[0]["notes"] == "理由"
    assert rows[0]["llm_total_tokens"] == 123
    stats = journal.review(symbol="600519.SS")
    assert stats["total"] == 1
    assert stats["by_action"] == {"buy": 1}
    assert stats["tokens_total"] == 123


# ---------------- backtest.llm_decide_factory ----------------


class FakeLLM:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def chat(self, prompt, system=""):
        self.calls.append((prompt, system))
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply


def test_llm_decide_factory_too_few_bars():
    llm = FakeLLM("never used")
    decide = bt.llm_decide_factory(llm=llm)
    assert decide(_bars(4)) == ("hold", 0.5, "K 线不足")
    assert llm.calls == []


def test_llm_decide_factory_parses_markdown_fenced_json():
    reply = '```json\n{"action": "buy", "confidence": 0.75, "reason": "放量突破"}\n```'
    llm = FakeLLM(reply)
    decide = bt.llm_decide_factory(llm=llm)
    action, conf, reason = decide(_bars(30))
    assert action == "buy"
    assert conf == pytest.approx(0.75)
    assert reason == "放量突破"
    prompt, system = llm.calls[0]
    assert "最近 10 根日 K 线" in prompt
    assert "SMA5=" in prompt and "SMA20=" in prompt
    assert "2026-01-21" in prompt  # 只取最近 10 根（30-10 偏移）
    assert "2026-01-01" not in prompt
    assert system == "只返回 JSON，不要客套。"


def test_llm_decide_factory_extracts_json_from_prose_and_clamps():
    reply = '思考过程... {"action":"sell","confidence":2.5,"reason":"' + "x" * 100 + '"} 完毕'
    decide = bt.llm_decide_factory(llm=FakeLLM(reply))
    action, conf, reason = decide(_bars(10))
    assert action == "sell"
    assert conf == 1.0
    assert len(reason) == 80


def test_llm_decide_factory_invalid_action_becomes_hold():
    decide = bt.llm_decide_factory(llm=FakeLLM('{"action": "short", "confidence": 0.4}'))
    action, conf, reason = decide(_bars(10))
    assert action == "hold"
    assert conf == pytest.approx(0.4)
    assert reason == ""


def test_llm_decide_factory_no_json_object_defaults():
    decide = bt.llm_decide_factory(llm=FakeLLM("我觉得可以买"))
    assert decide(_bars(10)) == ("hold", 0.5, "")


def test_llm_decide_factory_malformed_json_and_bad_confidence():
    decide = bt.llm_decide_factory(llm=FakeLLM("{bad json}"))
    assert decide(_bars(10)) == ("hold", 0.3, "LLM 解析失败: JSONDecodeError")

    decide2 = bt.llm_decide_factory(
        llm=FakeLLM('{"action": "buy", "confidence": "high"}'))
    assert decide2(_bars(10)) == ("hold", 0.3, "LLM 解析失败: ValueError")

    decide3 = bt.llm_decide_factory(llm=FakeLLM(RuntimeError("api down")))
    assert decide3(_bars(10)) == ("hold", 0.3, "LLM 解析失败: RuntimeError")


def test_llm_decide_factory_default_get_llm(monkeypatch):
    fake = FakeLLM('{"action": "buy", "confidence": 0.6, "reason": "ok"}')
    monkeypatch.setattr("alphalith.llm.get_llm", lambda: fake)
    decide = bt.llm_decide_factory()
    assert decide(_bars(20))[0] == "buy"
    assert len(fake.calls) == 1
