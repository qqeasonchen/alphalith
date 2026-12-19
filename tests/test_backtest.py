"""backtest.py 离线测试：合成 K 线下运行 7 策略与指标。"""
import json

import pytest

from alphalith.backtest import (
    STRATEGIES,
    BacktestResult,
    default_decide,
    render_backtest,
    run_backtest,
    to_dict,
)
from alphalith.data import Bar


def _make_bars(n: int = 60) -> list[Bar]:
    """构造温和上行 + 小幅波动的合成日线，保证多条策略有信号。"""
    bars = []
    price = 100.0
    for i in range(n):
        # 前 25 天缓涨，中间 15 天回调，后面再拉回
        if i < 25:
            price *= 1.008
        elif i < 40:
            price *= 0.994
        else:
            price *= 1.006
        wobble = 0.998 if i % 2 else 1.002
        close = round(price * wobble, 2)
        bars.append(Bar(
            date=f"2026-01-{i + 1:02d}",
            open=round(close * 0.998, 2),
            high=round(close * 1.01, 2),
            low=round(close * 0.99, 2),
            close=close,
            volume=1_000_000 + i * 1000,
        ))
    return bars


def test_strategies_registry():
    assert set(STRATEGIES) == {
        "ma_cross", "macd", "rsi", "bollinger", "momentum", "reversal",
    }
    # llm 策略由 llm_decide_factory 单独构造，不放进纯技术策略表
    assert "llm" not in STRATEGIES


def test_default_decide_needs_history():
    bars = _make_bars(10)
    action, conf, reason = default_decide(bars)
    assert action == "hold" and "数据不足" in reason
    assert 0.0 <= conf <= 1.0


def test_run_backtest_offline(monkeypatch):
    import alphalith.backtest as bt

    bars = _make_bars(60)
    monkeypatch.setattr(bt, "load_history", lambda symbol, days=60: bars)

    r = run_backtest("600519", days=60, horizon=5, strategy="ma_cross")
    assert isinstance(r, BacktestResult)
    assert r.symbol == "600519.SS"
    assert r.market == "a_stock"
    assert r.bars == 60
    assert r.n_buy + r.n_sell + r.n_hold == len(r.trades) == 60 - 5
    assert len(r.bar_closes) == 60
    # 指标基本区间
    assert 0.0 <= r.win_rate <= 1.0
    assert r.max_drawdown <= 0.0
    assert r.sharpe == r.sharpe  # 非 NaN
    # to_dict 可 JSON 序列化
    d = to_dict(r)
    json.dumps(d)
    assert d["symbol"] == "600519.SS" and d["bars"] == 60
    text = render_backtest(r)
    assert "回测" in text and "600519.SS" in text


def test_run_backtest_all_strategies_execute(monkeypatch):
    import alphalith.backtest as bt

    bars = _make_bars(60)
    monkeypatch.setattr(bt, "load_history", lambda symbol, days=60: bars)
    for name in STRATEGIES:
        r = run_backtest("0700.HK", days=60, horizon=5, strategy=name)
        assert r.bars == 60
        assert len(r.trades) == 55
        assert r.market == "hk_stock"


def test_run_backtest_empty_history(monkeypatch):
    import alphalith.backtest as bt

    monkeypatch.setattr(bt, "load_history", lambda symbol, days=60: [])
    r = run_backtest("NVDA", days=60)
    assert r.bars == 0 and r.trades == []
    assert "未拉到" in render_backtest(r)


def test_custom_decide_fn(monkeypatch):
    import alphalith.backtest as bt

    bars = _make_bars(12)
    monkeypatch.setattr(bt, "load_history", lambda symbol, days=12: bars)

    def always_buy(bars_so_far):
        return ("buy", 0.9, "always")

    # 用提供的 bars 前 12 根，horizon=1 → 11 笔全 buy
    r = run_backtest("600519", days=12, horizon=1, decide_fn=always_buy)
    assert len(r.trades) == 11
    assert all(t.action == "buy" for t in r.trades)
    assert all(t.confidence == 0.9 for t in r.trades)
    expected_total = sum(
        (bars[i + 1].close - bars[i].close) / bars[i].close for i in range(11)
    )
    assert r.total_pnl == expected_total


def test_risk_metrics_with_synthetic_trades():
    from alphalith.backtest import Trade

    r = BacktestResult(
        symbol="X", market="a_stock", bars=10, horizon=5,
        trades=[
            Trade("d1", "buy", 10, 5, "d6", 11, 0.10),
            Trade("d2", "buy", 10, 5, "d7", 9, -0.10),
            Trade("d3", "buy", 10, 5, "d8", 12, 0.20),
            Trade("d4", "hold", 10, 5, "d9", 10, 0.0),
        ],
    )
    assert r.actionable and len(r.actionable) == 3
    assert r.win_rate == pytest.approx(2 / 3)
    assert r.total_pnl == pytest.approx(0.20)
    assert r.max_drawdown <= 0
    assert r.best is not None and r.best.pnl_pct == 0.20
    assert r.worst is not None and r.worst.pnl_pct == -0.10
