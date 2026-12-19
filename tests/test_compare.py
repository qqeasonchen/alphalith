"""v0.5 跨市场 compare 测试：排序、错误隔离、渲染、CLI、离线端到端。"""
import json

import pytest

import alphalith
from alphalith import comparison as compare_mod
from alphalith.comparison import (
    CompareResult,
    CompareRow,
    compare,
    render_compare_html,
    render_compare_markdown,
    render_compare_text,
)
from alphalith.market import Market, UnknownSymbolError
from alphalith.schema import Decision, FeeBreakdown


def _decision(
    symbol: str,
    market: Market,
    currency: str,
    action: str,
    confidence: float,
    entry: float,
    stop: float,
    target: float,
    *,
    signal=None,
    fees: float = 0.0,
    breakeven: float = 0.0,
) -> Decision:
    return Decision(
        symbol=symbol,
        market=market,
        currency=currency,
        action=action,
        confidence=confidence,
        entry_price=entry,
        stop_loss=stop,
        take_profit=target,
        suggested_shares=100,
        fees=FeeBreakdown(total=fees, breakeven_pct=breakeven),
        extra={"signal_score_total": signal} if signal is not None else {},
    )


@pytest.fixture
def fake_market(monkeypatch):
    """把 compare.analyze 替换为三市场 + 两种失败的确定性版本。"""
    data = {
        "600519": _decision(
            "600519.SS", Market.A_STOCK, "CNY", "buy", 0.80,
            1000.0, 970.0, 1060.0, signal=-0.3, fees=8.0, breakeven=0.008,
        ),
        "0700.HK": _decision(
            "0700.HK", Market.HK_STOCK, "HKD", "buy", 0.60,
            300.0, 285.0, 318.0, fees=12.0, breakeven=0.04,
        ),
        "NVDA": _decision(
            "NASDAQ:NVDA", Market.US_STOCK, "USD", "sell", 0.70,
            100.0, 103.0, 94.0,
        ),
    }

    def _fake_analyze(sym, depth="quick", persist=False):
        if sym == "BAD":
            raise UnknownSymbolError("无法识别中文标的")
        if sym == "ERR":
            raise RuntimeError("boom")
        return data[sym]

    monkeypatch.setattr(compare_mod, "analyze", _fake_analyze)
    return data


# ─────────────────────── 排序与公式 ───────────────────────
def test_compare_ranks_across_markets(fake_market):
    res = compare(["600519", "0700.HK", "NVDA"])
    assert isinstance(res, CompareResult)
    assert len(res.rows) == 3
    assert res.errors == []
    # 600519: 0.8 + 0.1*(-0.3) + 0.05(盈亏比 2.0) = 0.82
    assert res.rows[0].symbol == "600519.SS"
    assert res.rows[0].composite_score == pytest.approx(0.82)
    assert res.rows[0].risk_reward == pytest.approx(2.0)
    assert res.rows[0].stop_pct == pytest.approx(-3.0)
    assert res.rows[0].target_pct == pytest.approx(6.0)
    assert res.rows[0].rank == 1
    # 0700.HK: 0.6 + 0.05*(0.2*... rr=18/15=1.2 → +0.01) = 0.61
    assert res.rows[1].symbol == "0700.HK"
    assert res.rows[1].composite_score == pytest.approx(0.61)
    # NVDA sell：方向 -1，止损在入场价上方 → rr=0 → -0.7-0.05 = -0.75
    assert res.rows[2].symbol == "NASDAQ:NVDA"
    assert res.rows[2].composite_score == pytest.approx(-0.75)
    assert [r.rank for r in res.rows] == [1, 2, 3]
    assert res.winner == "600519.SS"
    assert res.depth == "quick"


def test_compare_error_isolation(fake_market):
    res = compare(["600519", "BAD", "ERR", "  ", "NVDA"])
    assert len(res.rows) == 2
    assert len(res.errors) == 3
    err_inputs = {e["input"]: e["error"] for e in res.errors}
    assert "BAD" in err_inputs and "无法识别中文标的" in err_inputs["BAD"]
    assert "ERR" in err_inputs and "RuntimeError: boom" in err_inputs["ERR"]
    assert "空标的" in " ".join(err_inputs.values())
    # 失败标的不会影响成功标的排名
    assert [r.symbol for r in res.rows] == ["600519.SS", "NASDAQ:NVDA"]
    assert res.winner == "600519.SS"


def test_compare_empty_raises():
    with pytest.raises(ValueError):
        compare([])


def test_compare_all_failed_returns_errors(fake_market):
    res = compare(["BAD", "ERR"])
    assert res.rows == []
    assert res.winner is None
    assert len(res.errors) == 2
    assert "没有成功分析的标的" in render_compare_text(res)
    assert "无可对比标的" not in render_compare_markdown(res)


def test_compare_progress_callback(fake_market):
    seen = []
    compare(
        ["600519", "0700.HK", "NVDA"],
        progress_cb=lambda sym, i, n: seen.append((sym, i, n)),
    )
    assert seen == [("600519", 1, 3), ("0700.HK", 2, 3), ("NVDA", 3, 3)]


# ─────────────────────── 序列化与渲染 ───────────────────────
def test_to_dict_json_serializable(fake_market):
    res = compare(["600519", "0700.HK", "NVDA", "BAD"])
    payload = json.dumps(res.to_dict(), ensure_ascii=False)
    loaded = json.loads(payload)
    assert loaded["winner"] == "600519.SS"
    assert len(loaded["rows"]) == 3
    assert loaded["rows"][0]["ok"] is True
    assert loaded["errors"][0]["input"] == "BAD"
    assert loaded["rows"][0]["signal_score"] == pytest.approx(-0.3)


def test_markdown_table_contents(fake_market):
    res = compare(["600519", "0700.HK", "NVDA", "BAD"])
    md = render_compare_markdown(res)
    assert "# 🪨 Alphalith 跨市场对比" in md
    assert "| 排名 | 标的 | 市场 | 决策 |" in md
    assert "600519.SS" in md and "0700.HK" in md and "NASDAQ:NVDA" in md
    assert "买入" in md and "卖出" in md
    assert "🇨🇳 A股" in md and "🇭🇰 港股" in md and "🇺🇸 美股" in md
    assert "相对最优" in md
    assert "未参与对比的标的" in md and "`BAD`" in md


def test_text_and_html_render(fake_market):
    res = compare(["600519", "NVDA"])
    txt = render_compare_text(res)
    assert "跨市场对比" in txt and "600519.SS" in txt and "相对最优" in txt
    html = render_compare_html(res)
    assert html.startswith("<!DOCTYPE html>")
    assert "600519.SS" in html and "NASDAQ:NVDA" in html
    assert "http://" not in html and "https://" not in html  # 自包含
    assert html.count("<tr>") >= 2


def test_html_with_errors():
    res = CompareResult(
        rows=[],
        errors=[{"input": "<bad>", "error": "x & y"}],
        depth="quick",
        winner=None,
    )
    html = render_compare_html(res)
    assert "&lt;bad&gt;" in html and "x &amp; y" in html
    assert "未参与对比" in html


def test_row_ok_flag():
    assert CompareRow(input_symbol="x").ok is True
    assert CompareRow(input_symbol="x", error="e").ok is False


# ─────────────────────── CLI ───────────────────────
def test_cli_compare_json_and_html(fake_market, tmp_path, capsys):
    from alphalith.cli import main

    out_html = tmp_path / "cmp" / "compare.html"
    rc = main([
        "compare", "600519", "0700.HK", "NVDA", "BAD",
        "--json", "--html", str(out_html),
    ])
    assert rc == 0
    out = capsys.readouterr().out
    # stdout 第一段是 JSON，后面附了 HTML 生成提示
    payload = json.loads(out[: out.rfind("}") + 1])
    assert payload["winner"] == "600519.SS"
    assert len(payload["errors"]) == 1
    assert out_html.exists()
    content = out_html.read_text(encoding="utf-8")
    assert "Alphalith · 跨市场对比" in content and "600519.SS" in content


def test_cli_compare_text_mode(fake_market, capsys):
    from alphalith.cli import main

    rc = main(["compare", "600519", "NVDA"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "跨市场对比" in out and "相对最优" in out


def test_cli_compare_no_rows_returns_1(fake_market, capsys):
    from alphalith.cli import main

    rc = main(["compare", "BAD", "ERR"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "没有成功分析的标的" in out


# ─────────────────────── 离线端到端（真实 analyze + StubLLM） ───────────────────────
def test_compare_offline_end_to_end(offline):
    res = compare(["600519", "0700.HK", "NVDA"], depth="quick")
    assert len(res.rows) == 3, res.errors
    assert {r.market for r in res.rows} == {"a_stock", "hk_stock", "us_stock"}
    assert {r.currency for r in res.rows} == {"CNY", "HKD", "USD"}
    assert res.winner in {r.symbol for r in res.rows}
    # 排名分数单调不增
    scores = [r.composite_score for r in res.rows]
    assert scores == sorted(scores, reverse=True)
    # 金额字段来自各处规则引擎的默认计算
    for r in res.rows:
        assert r.entry_price > 0
        assert r.stop_pct < 0 < r.target_pct
    # 包顶层导出
    assert alphalith.compare is compare
