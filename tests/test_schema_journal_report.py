"""schema / journal / report 离线测试。"""
import json

import pytest

from alphalith import journal
from alphalith.report import render, render_text
from alphalith.schema import (
    AgentReport,
    Decision,
    DebateRound,
    FeeBreakdown,
    ManagerReport,
    RiskReview,
    SituationSummary,
    TraderReport,
)
from alphalith.market import Market


def _sample_decision(symbol="600519.SS", action="buy"):
    return Decision(
        symbol=symbol,
        market=Market.A_STOCK,
        currency="CNY",
        action=action,
        confidence=0.78,
        suggested_shares=100,
        entry_price=1500.0,
        stop_loss=1455.0,
        take_profit=1590.0,
        agent_reports=[
            AgentReport(name=n, stance="bullish", confidence=0.7, summary=f"{n} 摘要")
            for n in ("技术分析师", "基本面分析师", "新闻分析师", "情绪分析师")
        ],
        situation_summary=SituationSummary(
            snapshot_text="形势偏多", key_drivers=["AI 需求"]
        ),
        debate=[DebateRound(bull="看多理由", bear="看空理由")],
        manager_report=ManagerReport(summary="经理汇总", stance="bullish", confidence=0.7),
        trader_report=TraderReport(action="buy", confidence=0.7, reasoning="分批建仓"),
        risk_reviews=[RiskReview(
            aggressive="同意", aggressive_stance="approve",
            conservative="注意回撤", conservative_stance="modify",
            neutral="中性", neutral_stance="approve",
            final_verdict="批准",
        )],
        reasoning="综合看多，建议买入",
        market_warnings=["T+1：今日买入次日才能卖出"],
        fees=FeeBreakdown(commission=5.0, transfer_fee=1.5, total=6.5, breakeven_pct=0.004),
        extra={
            "depth": "standard", "llm": "stub", "data_source": "fallback",
            "llm_calls": 13, "llm_prompt_tokens": 1000,
            "llm_completion_tokens": 500, "llm_total_tokens": 1500,
        },
        id="ALH-TEST000001",
    )


# ─────────────────────── schema ───────────────────────
def test_confidence_is_clamped():
    assert Decision(symbol="X", market=Market.US_STOCK, currency="USD",
                    confidence=5.0).confidence == 1.0
    assert Decision(symbol="X", market=Market.US_STOCK, currency="USD",
                    confidence=-2.0).confidence == 0.0
    r = AgentReport(name="n", stance="neutral", confidence=9.9, summary="s")
    assert r.confidence == 1.0


def test_to_adp_json_structure_and_serializable():
    payload = _sample_decision().to_adp_json()
    text = json.dumps(payload, ensure_ascii=False)
    loaded = json.loads(text)
    assert loaded["adp_version"] == "1.0"
    assert loaded["symbol"] == "600519.SS"
    assert loaded["market"] == "a_stock"
    assert loaded["action"] == "buy"
    assert len(loaded["agent_reports"]) == 4
    assert loaded["situation_summary"]["snapshot_text"] == "形势偏多"
    assert loaded["debate"][0]["bull"] == "看多理由"
    assert loaded["fees"]["total"] == 6.5
    assert isinstance(loaded["timestamp"], str)
    assert loaded["extra"]["llm"] == "stub"


# ─────────────────────── journal ───────────────────────
def test_journal_save_history_review():
    d1 = _sample_decision("600519.SS", "buy")
    d2 = _sample_decision("0700.HK", "sell")
    d2.id = "ALH-TEST000002"
    d2.market = Market.HK_STOCK
    d2.currency = "HKD"
    d2.confidence = 0.4
    d2.suggested_shares = 200
    journal.save(d1)
    journal.save(d2)

    rows = journal.history(limit=10)
    assert len(rows) == 2
    ids = {r["id"] for r in rows}
    assert ids == {"ALH-TEST000001", "ALH-TEST000002"}

    only_a = journal.history(symbol="600519.SS")
    assert len(only_a) == 1 and only_a[0]["action"] == "buy"

    stats = journal.review()
    assert stats["total"] == 2
    assert stats["by_action"]["buy"] == 1 and stats["by_action"]["sell"] == 1
    assert stats["avg_confidence"] == pytest.approx(0.59)
    assert stats["tokens_total"] == 3000
    assert stats["by_llm"] == {"stub": 2}
    assert stats["by_source"] == {"fallback": 2}
    assert len(stats["latest"]) == 2


def test_journal_review_filter_by_symbol():
    journal.save(_sample_decision("600519.SS", "buy"))
    stats = journal.review(symbol="600519.SS")
    assert stats["total"] == 1
    assert stats["by_action"] == {"buy": 1}


def test_journal_review_empty_db():
    stats = journal.review()
    assert stats["total"] == 0
    assert stats["by_action"] == {}
    assert stats["avg_confidence"] == 0.0


# ─────────────────────── report ───────────────────────
def test_render_full_report_sections():
    d = _sample_decision()
    out = render(d)
    for heading in (
        "# Trading Analysis Report: 600519.SS",
        "## I. Analyst Team Reports",
        "## II. Research Team Decision",
        "## III. Trading Team Plan",
        "## IV. Risk Management Team Decision",
        "## V. Portfolio Manager Decision",
        "### 费用明细",
        "### 市场规则提示",
    ):
        assert heading in out
    assert "技术分析师" in out and "看多理由" in out and "看空理由" in out
    from alphalith import __version__
    assert f"Alphalith v{__version__}" in out
    # 交易员无 full_text 时走结构化兜底
    assert "FINAL TRANSACTION PROPOSAL" in out
    assert "市场规则提示" in out and "T+1" in out


def test_render_text_legacy():
    d = _sample_decision(action="sell")
    txt = render_text(d)
    assert "Alphalith · 慧投" in txt
    assert "决策：卖出" in txt
    assert "多空辩论" in txt


def test_render_handles_empty_optional_sections():
    d = Decision(
        symbol="NASDAQ:NVDA", market=Market.US_STOCK, currency="USD",
        action="hold", confidence=0.3, entry_price=100.0,
        stop_loss=95.0, take_profit=106.0,
    )
    out = render(d)
    assert "*(No debate rounds)*" in out
    assert "*(No risk reviews)*" in out
    assert "持有" in out
