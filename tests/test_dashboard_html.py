"""dashboard.py / html_report.py 渲染测试（离线合成回测结果）。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from alphalith import dashboard as dash
from alphalith import html_report as hr
from alphalith.backtest import BacktestResult, Trade, run_backtest
from alphalith.data import Bar


def _bars(n=60):
    bars = []
    price = 100.0
    for i in range(n):
        price *= 1.008 if i < 25 else (0.994 if i < 40 else 1.006)
        close = round(price * (0.998 if i % 2 else 1.002), 2)
        bars.append(Bar(date=f"2026-01-{i + 1:02d}", open=close * 0.998,
                        high=close * 1.01, low=close * 0.99, close=close,
                        volume=1_000_000 + i * 1000))
    return bars


@pytest.fixture
def bt_result(monkeypatch):
    import alphalith.backtest as bt
    bars = _bars(60)
    monkeypatch.setattr(bt, "load_history", lambda symbol, days=60: bars)
    return run_backtest("600519", days=60, horizon=5, strategy="ma_cross")


# ══════════════ html_report ══════════════
def test_make_payload_structure(bt_result):
    r = bt_result
    p = hr._make_payload(r)
    json.dumps(p)
    assert p["symbol"] == r.symbol
    assert p["market"] == r.market
    assert p["strategy"] == "ma_cross"
    assert p["dates"] == r.bar_dates
    assert p["closes"] == r.bar_closes
    assert len(p["bh_curve"]) == len(r.buy_hold_curve)
    assert len(p["eq_curve"]) == len(r.bar_dates)
    # 资金曲线从首笔信号日起填充（无信号处为 None）
    assert r.equity_curve, "需要至少一笔 actionable 交易"
    first_idx = r.bar_dates.index(r.equity_curve[0][0])
    assert p["eq_curve"][:first_idx] == [None] * first_idx
    assert all(v is not None for v in p["eq_curve"][first_idx:])
    assert p["eq_curve"][-1] == pytest.approx(r.equity_curve[-1][1])
    for t in p["trades"]:
        assert set(t) == {"date", "action", "price", "exit_date",
                          "exit_price", "pnl", "confidence", "reason"}
    m = p["metrics"]
    assert m["n_actionable"] == len(r.actionable)
    assert m["n_buy"] == r.n_buy and m["n_sell"] == r.n_sell and m["n_hold"] == r.n_hold
    assert m["win_rate"] == r.win_rate
    assert m["alpha"] == r.alpha_vs_bh


def test_render_html_single(bt_result):
    html = hr.render_html(bt_result)
    assert html.startswith("<!doctype html>")
    assert "__SYMBOL__" not in html and "__DATA_JSON__" not in html
    assert "__ALPHA_COLOR__" not in html
    assert bt_result.symbol in html
    assert "const D = {" in html
    assert '"strategy": "ma_cross"' in html
    # 嵌入的 JSON 可被解析
    assert "600519" in html


def test_render_compare_html(bt_result, monkeypatch):
    import alphalith.backtest as bt
    monkeypatch.setattr(bt, "load_history", lambda symbol, days=60: _bars(60))
    r2 = run_backtest("600519", days=60, horizon=5, strategy="rsi")
    review = '策略 A 更优，注意"回撤"风险\n第二行'
    html = hr.render_compare_html(bt_result, r2, llm_review=review)
    assert html.startswith("<!doctype html>")
    assert "__SYMBOL__" not in html
    assert "__DATA_A__" not in html and "__DATA_B__" not in html
    assert "ma_cross" in html and "rsi" in html
    # 引号/换行被转义后才注入 JS
    assert '\\"回撤\\"' in html
    assert "\\n第二行" in html


def test_render_compare_html_no_review(bt_result):
    html = hr.render_compare_html(bt_result, bt_result)
    assert "__LLM_REVIEW__" not in html
    assert bt_result.symbol in html


# ══════════════ dashboard ══════════════
def test_render_dashboard_injects_data(monkeypatch, bt_result):
    monkeypatch.setattr(dash, "load_market_data",
                        lambda sym: SimpleNamespace(quote=SimpleNamespace(
                            name="贵州茅台", price=1588.0, change_pct=1.5, volume=123456)))
    monkeypatch.setattr(dash, "run_backtest", lambda *a, **k: bt_result)
    monkeypatch.setattr(dash, "journal_history", lambda limit=20: [{
        "ts": "2026-01-02T10:00:00", "symbol": "600519.SS",
        "action": "buy", "confidence": 0.8, "llm": "stub",
    }])
    html = dash.render_dashboard(dash.DashboardConfig(symbols=["600519"]))
    assert "__QUOTES__" not in html and "__SNAPSHOTS__" not in html
    assert "__DECISIONS__" not in html and "__SYMBOLS__" not in html
    assert 'const SYMBOLS = ["600519"];' in html
    assert "贵州茅台" in html
    assert "2026-01-02T10:00:00" in html
    # 每个策略一条快照
    assert html.count('"strategy"') >= len(dash.STRATEGIES)


def test_render_dashboard_handles_failures(monkeypatch):
    monkeypatch.setattr(dash, "load_market_data",
                        lambda sym: (_ for _ in ()).throw(RuntimeError("down")))
    monkeypatch.setattr(dash, "run_backtest",
                        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    monkeypatch.setattr(dash, "journal_history",
                        lambda limit=20: (_ for _ in ()).throw(RuntimeError("db down")))
    html = dash.render_dashboard(dash.DashboardConfig(symbols=["600519", "NVDA"]))
    assert "__SYMBOLS__" not in html
    assert 'const SYMBOLS = ["600519", "NVDA"];' in html
    # 降级后行情卡片仍是 0
    assert '"price": 0' in html
    assert '"latest_action": "hold"' in html
    assert "const DECISIONS = [];" in html


def test_dashboard_default_symbols():
    cfg = dash.DashboardConfig()
    assert cfg.symbols == ["600519", "0700.HK", "NVDA"]
    assert cfg.backtest_days == 90 and cfg.backtest_horizon == 5
