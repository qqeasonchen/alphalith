"""模拟/实盘交易框架（v1.0）离线测试：费用、T+1、限价单、风控、信号执行、WebhookBroker、CLI。"""
from __future__ import annotations

import datetime
import json
import urllib.error
from types import SimpleNamespace

import pytest

from alphalith import cli
from alphalith import marketplace as mk
from alphalith import trading as tr
from alphalith.data import Bar


def _zero_cfg(**over):
    base = dict(
        commission_rate=0.0, min_commission=0.0, transfer_fee_rate=0.0,
        stamp_duty_rate=0.0, slippage_bps=0.0,
    )
    base.update(over)
    return tr.set_config(**base)


def _tomorrow() -> str:
    return (datetime.date.today() + datetime.timedelta(days=1)).strftime("%Y-%m-%d")


class FakeResp:
    def __init__(self, payload):
        self._body = payload if isinstance(payload, (str, bytes)) else json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body if isinstance(self._body, bytes) else self._body.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


# ────────────────────────────────────────────────────────────
# 配置
# ────────────────────────────────────────────────────────────
def test_config_defaults_set_validate_and_persist():
    cfg = tr.get_config()
    assert cfg["commission_rate"] == pytest.approx(0.0003)
    assert cfg["max_position_pct"] == pytest.approx(0.30)
    assert cfg["kill_switch"] is False and cfg["enforce_t1"] is True
    assert cfg["lot_size_a"] == 100

    c2 = tr.set_config(max_position_pct="0.2", kill_switch="on", lot_size_a="200", slippage_bps=0)
    assert c2["max_position_pct"] == pytest.approx(0.2)
    assert c2["kill_switch"] is True
    assert c2["lot_size_a"] == 200
    assert tr.get_config()["max_position_pct"] == pytest.approx(0.2)
    assert tr.set_config(kill_switch=0)["kill_switch"] is False
    assert tr.set_config(kill_switch="no")["kill_switch"] is False

    for bad in [
        {"unknown_key": 1},
        {"max_position_pct": 1.5},
        {"stop_loss_pct": -0.1},
        {"min_commission": -1},
        {"slippage_bps": "abc"},
        {"slippage_bps": float("nan")},
        {"lot_size_a": 0},
        {"kill_switch": "maybe"},
        {"commission_rate": "x"},
    ]:
        with pytest.raises(ValueError):
            tr.set_config(**bad)

    # 存储的 config 损坏 → 回退默认值
    with tr._tx() as conn:
        conn.execute("UPDATE meta SET value='{oops' WHERE key='config'")
    assert tr.get_config()["commission_rate"] == pytest.approx(0.0003)
    with tr._tx() as conn:
        conn.execute("UPDATE meta SET value=? WHERE key='config'", (json.dumps({"unknown": 1}),))
    assert tr.get_config()["enforce_t1"] is True


# ────────────────────────────────────────────────────────────
# 账户
# ────────────────────────────────────────────────────────────
def test_account_create_get_reset_and_validation():
    acc = tr.create_account("alice", 50000)
    assert acc["name"] == "alice" and acc["cash"] == 50000 and acc["initial_cash"] == 50000
    # 已存在且 reset=False → 原样返回
    acc2 = tr.create_account("alice", 99999)
    assert acc2["cash"] == 50000 and acc2["initial_cash"] == 50000
    with pytest.raises(ValueError):
        tr.create_account("", 1000)
    with pytest.raises(ValueError):
        tr.create_account("bob", 0)
    with pytest.raises(ValueError):
        tr.create_account("bob", "bad")  # type: ignore[arg-type]

    # 默认账户自动创建
    d = tr.get_account("default")
    assert d["cash"] == 100000 and d["initial_cash"] == 100000

    _zero_cfg()
    tr.place_order("alice", "600519", "buy", 100, price=10, trade_date="2026-01-05")
    assert tr.get_positions("alice")
    assert tr.get_orders("alice")
    rst = tr.reset_account("alice")
    assert rst["cash"] == 50000 and rst["initial_cash"] == 50000
    assert tr.get_positions("alice") == [] and tr.get_orders("alice") == []
    rst2 = tr.create_account("alice", 80000, reset=True)
    assert rst2["cash"] == 80000 and rst2["initial_cash"] == 80000


# ────────────────────────────────────────────────────────────
# 费用与手数
# ────────────────────────────────────────────────────────────
def test_calc_fees_a_stock_hk_us():
    fee, tax = tr.calc_fees("buy", 10.0, 100, "a_stock")
    assert fee == pytest.approx(5.01) and tax == 0.0
    fee, tax = tr.calc_fees("sell", 10.0, 100, "a_stock")
    assert fee == pytest.approx(5.01) and tax == pytest.approx(0.5)
    fee, tax = tr.calc_fees("sell", 100.0, 10, "us_stock")
    assert fee == pytest.approx(5.0) and tax == 0.0
    fee, tax = tr.calc_fees("sell", 100.0, 10, "hk_stock")
    assert fee == pytest.approx(5.0) and tax == 0.0
    # 大额：佣金按费率（不再是最低 5 元），过户费 0.001%，印花税 0.05%
    fee, tax = tr.calc_fees("sell", 1000.0, 100, "a_stock")
    assert fee == pytest.approx(31.0) and tax == pytest.approx(50.0)
    # 也接受 Market 枚举
    from alphalith.market import Market
    fee2, tax2 = tr.calc_fees("buy", 1000.0, 100, Market.A_STOCK)
    assert fee2 == pytest.approx(31.0) and tax2 == 0.0


def test_buy_fills_with_slippage_and_fees_deducted():
    acc = tr.create_account("feeacc", 100000)
    order = tr.place_order("feeacc", "600519", "buy", 100, price=100)
    assert order["status"] == "filled"
    assert order["filled_price"] == pytest.approx(100.05)  # 5bp 滑点
    assert order["filled_qty"] == 100 and order["quantity"] == 100
    assert order["fee"] == pytest.approx(5.1)
    assert order["tax"] == 0.0
    assert order["amount"] == pytest.approx(10005.0)
    assert order["symbol"] == "600519.SS"
    acct = tr.get_account("feeacc")
    assert acct["cash"] == pytest.approx(100000 - 10005.0 - 5.1, abs=0.01)
    pos = tr.get_positions("feeacc")[0]
    assert pos["avg_cost"] == pytest.approx(100.05)
    assert pos["quantity"] == 100
    assert tr.account_summary("feeacc")["equity"] == pytest.approx(100000 - 5.1, abs=0.02)


def test_order_validation_errors():
    tr.create_account("val", 100000)
    with pytest.raises(ValueError) as ei:
        tr.place_order("val", "600519", "buy", 150, price=10)
    assert "整数倍" in str(ei.value)
    with pytest.raises(ValueError) as ei:
        tr.place_order("val", "600519", "buy", 100.5, price=10)
    assert "整数股" in str(ei.value)
    with pytest.raises(ValueError):
        tr.place_order("val", "600519", "hold", 100, price=10)
    with pytest.raises(ValueError):
        tr.place_order("val", "600519", "buy", 100, price=10, order_type="stop")
    with pytest.raises(ValueError):
        tr.place_order("val", "600519", "buy", 0, price=10)
    with pytest.raises(ValueError):
        tr.place_order("val", "600519", "buy", "x", price=10)  # type: ignore[arg-type]
    with pytest.raises(ValueError) as ei:
        tr.place_order("val", "600519", "buy", 100, price=10, order_type="limit")
    assert "limit_price" in str(ei.value)
    with pytest.raises(ValueError):
        tr.place_order("val", "不存在股票", "buy", 100, price=10)
    # price=None 且行情不可用 → ValueError（monkeypatch 行情）
    import alphalith.trading as tmod
    orig = tmod._resolve_price
    tmod._resolve_price = lambda symbol, price: (_ for _ in ()).throw(ValueError("无法获取行情"))
    try:
        with pytest.raises(ValueError):
            tr.place_order("val", "600519", "buy", 100)
    finally:
        tmod._resolve_price = orig


# ────────────────────────────────────────────────────────────
# 持仓 / T+1 / 拒绝订单
# ────────────────────────────────────────────────────────────
def test_avg_cost_multiple_buys_and_t1_settlement():
    _zero_cfg()
    tr.create_account("avg", 100000)
    o1 = tr.place_order("avg", "600519", "buy", 100, price=10, trade_date="2026-01-05")
    assert o1["status"] == "filled"
    pos = tr.get_positions("avg")[0]
    assert pos["quantity"] == 100 and pos["avg_cost"] == pytest.approx(10.0)
    assert pos["available_qty"] == 0  # T+1 冻结

    o2 = tr.place_order("avg", "600519", "buy", 100, price=20, trade_date="2026-01-06")
    assert o2["status"] == "filled"
    pos = tr.get_positions("avg")[0]
    assert pos["quantity"] == 200
    assert pos["avg_cost"] == pytest.approx(15.0)
    assert pos["available_qty"] == 100  # 首日 100 股已结算可用
    assert tr.get_account("avg")["cash"] == pytest.approx(97000.0)


def test_t1_reject_same_day_and_allow_next_day():
    _zero_cfg()
    tr.create_account("t1", 100000)
    buy = tr.place_order("t1", "600519", "buy", 100, price=10, trade_date="2026-01-05")
    assert buy["status"] == "filled"
    rej = tr.place_order("t1", "600519", "sell", 100, price=11, trade_date="2026-01-05")
    assert rej["status"] == "rejected" and "T+1" in rej["note"]
    assert tr.get_positions("t1")[0]["quantity"] == 100

    # 显式 settle 后可用
    tr.settle("t1", "2026-01-06")
    assert tr.get_positions("t1")[0]["available_qty"] == 100
    ok = tr.place_order("t1", "600519", "sell", 100, price=11, trade_date="2026-01-06")
    assert ok["status"] == "filled"
    assert ok["realized_pnl"] == pytest.approx(100.0)
    assert tr.get_positions("t1") == []
    assert tr.get_account("t1")["cash"] == pytest.approx(100100.0)
    statuses = [o["status"] for o in tr.get_orders("t1")]
    assert statuses == ["filled", "rejected", "filled"]

    # 美股无 T+1：当日买当日卖
    tr.create_account("us", 100000)
    b = tr.place_order("us", "NVDA", "buy", 10, price=100, trade_date="2026-01-05")
    assert b["status"] == "filled" and b["symbol"] == "NASDAQ:NVDA"
    s = tr.place_order("us", "NVDA", "sell", 10, price=110, trade_date="2026-01-05")
    assert s["status"] == "filled" and s["realized_pnl"] == pytest.approx(100.0)
    assert tr.get_account("us")["cash"] == pytest.approx(100100.0)

    # 关闭 enforce_t1 后当日可卖（可用数量按持仓计算）
    _zero_cfg(enforce_t1=False)
    tr.create_account("not1", 100000)
    tr.place_order("not1", "600519", "buy", 100, price=10, trade_date="2026-01-05")
    pos = tr.get_positions("not1")[0]
    assert pos["available_qty"] == 100
    o = tr.place_order("not1", "600519", "sell", 50, price=10, trade_date="2026-01-05")
    assert o["status"] == "filled"
    pos = tr.get_positions("not1")[0]
    assert pos["quantity"] == 50 and pos["available_qty"] == 50


def test_rejections_cash_position_and_order_history():
    _zero_cfg(max_position_pct=1.0)
    tr.create_account("rej", 1000)
    o = tr.place_order("rej", "600519", "buy", 100, price=10)  # 需要 1000 但还要多买？1000+0 fees = 1000 恰好够
    assert o["status"] == "filled"
    o2 = tr.place_order("rej", "600519", "buy", 100, price=10, check_risk=False)
    assert o2["status"] == "rejected" and "资金不足" in o2["note"]
    o3 = tr.place_order("rej", "0700.HK", "sell", 100, price=10)
    assert o3["status"] == "rejected" and "无持仓" in o3["note"]
    o4 = tr.place_order("rej", "600519", "sell", 200, price=10, trade_date="2026-01-05")
    assert o4["status"] == "rejected" and "持仓不足" in o4["note"]
    rejected = tr.get_orders("rej", status="rejected")
    assert len(rejected) == 3
    assert tr.get_orders("rej", limit=2)[0]["id"] == o4["id"]
    assert [x["status"] for x in tr.get_orders("rej")] == ["rejected", "rejected", "rejected", "filled"]


def test_partial_sell_realized_pnl_and_account_summary():
    _zero_cfg()
    tr.create_account("pnl", 100000)
    tr.place_order("pnl", "600519", "buy", 200, price=10, trade_date="2026-01-05")
    sell = tr.place_order("pnl", "600519", "sell", 100, price=12, trade_date="2026-01-06")
    assert sell["status"] == "filled"
    assert sell["realized_pnl"] == pytest.approx(200.0)

    s = tr.account_summary("pnl")
    assert s["position_count"] == 1
    assert s["cash"] == pytest.approx(99200.0)
    assert s["market_value"] == pytest.approx(1200.0)  # last_price=12
    assert s["equity"] == pytest.approx(100400.0)
    assert s["total_return_pct"] == pytest.approx(0.4)
    assert s["realized_pnl"] == pytest.approx(200.0)
    assert s["unrealized_pnl"] == pytest.approx(200.0)
    assert s["positions"][0]["avg_cost"] == pytest.approx(10.0)

    # 传入 price_fn：市值与浮盈按新价重估
    s2 = tr.account_summary("pnl", price_fn=lambda sym: 13.0)
    assert s2["market_value"] == pytest.approx(1300.0)
    assert s2["unrealized_pnl"] == pytest.approx(300.0)
    assert s2["equity"] == pytest.approx(100500.0)
    # price_fn 抛错 → 回退 last_price
    def bad_fn(sym):
        raise RuntimeError("quote down")
    s3 = tr.account_summary("pnl", price_fn=bad_fn)
    assert s3["market_value"] == pytest.approx(1200.0)
    pos = tr.get_positions("pnl", price_fn=bad_fn)[0]
    assert pos["price"] == pytest.approx(12.0)

    # 卖光后 realized 保留、持仓归零
    tr.place_order("pnl", "600519", "sell", 100, price=15, trade_date="2026-01-06")
    s4 = tr.account_summary("pnl")
    assert s4["position_count"] == 0 and s4["positions"] == []
    assert s4["realized_pnl"] == pytest.approx(200.0 + 500.0)
    assert s4["unrealized_pnl"] == 0.0
    assert s4["equity"] == pytest.approx(s4["cash"])


# ────────────────────────────────────────────────────────────
# 限价单
# ────────────────────────────────────────────────────────────
def test_limit_orders_open_fill_cancel():
    _zero_cfg()
    tr.create_account("lim", 100000)
    # 买单限价低于市价 → 挂起
    o = tr.place_order("lim", "NVDA", "buy", 10, price=100, order_type="limit", limit_price=95)
    assert o["status"] == "open" and "未触及" in o["note"]
    assert tr.get_account("lim")["cash"] == 100000 and tr.get_positions("lim") == []
    assert tr.get_orders("lim", status="open")[0]["id"] == o["id"]
    assert tr.cancel_order("lim", o["id"]) is True
    assert tr.cancel_order("lim", o["id"]) is False
    assert tr.cancel_order("lim", 99999) is False

    # 买单限价高于市价 → 以市价成交
    f1 = tr.place_order("lim", "NVDA", "buy", 10, price=100, order_type="limit", limit_price=105)
    assert f1["status"] == "filled" and f1["filled_price"] == pytest.approx(100.0)
    assert f1["order_type"] == "limit" and f1["limit_price"] == 105

    # 卖单限价高于市价 → 挂起
    s_open = tr.place_order("lim", "NVDA", "sell", 10, price=100, order_type="limit", limit_price=120)
    assert s_open["status"] == "open"
    assert tr.cancel_order("lim", s_open["id"]) is True

    # 卖单限价低于市价 → 以市价成交，实现盈亏
    s_fill = tr.place_order("lim", "NVDA", "sell", 10, price=110, order_type="limit", limit_price=105)
    assert s_fill["status"] == "filled" and s_fill["filled_price"] == pytest.approx(110.0)
    assert s_fill["realized_pnl"] == pytest.approx(100.0)
    # 全部订单按时间倒序
    assert len(tr.get_orders("lim")) == 4
    assert tr.get_orders("lim")[0]["id"] == s_fill["id"]


# ────────────────────────────────────────────────────────────
# 风控
# ────────────────────────────────────────────────────────────
def test_risk_position_cap_kill_switch_and_daily_loss():
    _zero_cfg(max_position_pct=0.3, max_daily_loss_pct=0.05)
    tr.create_account("risk", 100000)
    ok = tr.place_order("risk", "600519", "buy", 2000, price=10)  # 20000 <= 30000
    assert ok["status"] == "filled"
    over = tr.place_order("risk", "600519", "buy", 2000, price=10)  # 40000 > 30000
    assert over["status"] == "rejected" and "仓位上限" in over["note"]
    # 跳过风控可成交
    bypass = tr.place_order("risk", "600519", "buy", 2000, price=10, check_risk=False)
    assert bypass["status"] == "filled"

    tr.set_config(kill_switch=True)
    killed = tr.place_order("risk", "600519", "buy", 100, price=10)
    assert killed["status"] == "rejected" and "熔断开关" in killed["note"]
    tr.set_config(kill_switch=False)

    tr.create_account("loss", 100000)
    tr.place_order("loss", "600519", "buy", 1000, price=10, trade_date="2026-01-05")
    sell = tr.place_order("loss", "600519", "sell", 1000, price=5, trade_date="2026-01-06")
    assert sell["status"] == "filled"
    assert sell["realized_pnl"] == pytest.approx(-5000.0)
    blocked = tr.place_order("loss", "0700.HK", "buy", 100, price=10, trade_date="2026-01-06")
    assert blocked["status"] == "rejected" and "单日最大亏损" in blocked["note"]
    # 次日亏损重新计算 → 允许买入
    nxt = tr.place_order("loss", "0700.HK", "buy", 100, price=10, trade_date="2026-01-07")
    assert nxt["status"] == "filled"

    # max_daily_loss_pct=0 关闭该限制
    _zero_cfg(max_daily_loss_pct=0.0, max_position_pct=1.0)
    tr.create_account("nolimit", 100000)
    tr.place_order("nolimit", "600519", "buy", 1000, price=10, trade_date="2026-01-05")
    tr.place_order("nolimit", "600519", "sell", 1000, price=1, trade_date="2026-01-06")
    assert tr.place_order("nolimit", "600519", "buy", 100, price=10, trade_date="2026-01-06")["status"] == "filled"


# ────────────────────────────────────────────────────────────
# 止损 / 止盈 / 信号执行
# ────────────────────────────────────────────────────────────
def test_stop_loss_and_take_profit_exits():
    _zero_cfg(stop_loss_pct=0.08, take_profit_pct=0.20)
    tr.create_account("sl", 100000)
    tr.place_order("sl", "600519", "buy", 100, price=10, trade_date="2026-01-05")
    # 未触发
    assert tr.check_exits("sl", price_fn=lambda s: 10.5) == []
    # 止损（仅检查，不下单）
    sig = tr.check_exits("sl", price_fn=lambda s: 9.1, auto=False)
    assert len(sig) == 1 and sig[0]["trigger"] == "stop_loss"
    assert sig[0]["executed"] is False and "止损" in sig[0]["reason"]
    assert tr.get_positions("sl")[0]["quantity"] == 100
    # 自动止损卖出（trade_date 用今天，早于买入日 2026-01-05 已结算）
    res = tr.check_exits("sl", price_fn=lambda s: 9.1, auto=True)
    assert res[0]["executed"] is True and res[0]["order"]["status"] == "filled"
    assert res[0]["order"]["realized_pnl"] == pytest.approx(-90.0)
    assert tr.get_positions("sl") == []

    tr.create_account("tp", 100000)
    tr.place_order("tp", "600519", "buy", 100, price=10, trade_date="2026-01-05")
    res2 = tr.check_exits("tp", price_fn=lambda s: 12.5, auto=True)
    assert res2[0]["trigger"] == "take_profit" and res2[0]["executed"] is True
    assert res2[0]["order"]["realized_pnl"] == pytest.approx(250.0)

    # 当日买入（T+1 不可卖）→ 触发信号但跳过自动卖出
    today = datetime.date.today().strftime("%Y-%m-%d")
    tr.create_account("t1sl", 100000)
    tr.place_order("t1sl", "600519", "buy", 100, price=10, trade_date=today)
    res3 = tr.check_exits("t1sl", price_fn=lambda s: 8.0, auto=True)
    assert res3[0]["trigger"] == "stop_loss" and res3[0]["executed"] is False
    assert "T+1" in res3[0]["reason"]
    assert tr.get_positions("t1sl")[0]["quantity"] == 100


def test_execute_signal_buy_hold_sell_and_budget():
    _zero_cfg(trade_size_pct=0.10, max_position_pct=0.5)
    tr.create_account("sig", 100000)
    r = tr.execute_signal("sig", "600519", "buy", confidence=0.8, price=10.0, strategy="unit")
    assert r["executed"] is True and r["order"]["status"] == "filled"
    assert r["order"]["quantity"] == 900  # floor(100000*0.1*0.98 / 10 / 100)*100
    assert r["order"]["strategy"] == "unit"
    assert tr.get_account("sig")["cash"] == pytest.approx(91000.0)

    hold = tr.execute_signal("sig", "600519", "hold", price=10.0)
    assert hold["executed"] is False and "hold" in hold["reason"]

    # 当日卖出触发 T+1 拒绝
    blocked = tr.execute_signal("sig", "600519", "sell", price=11.0)
    assert blocked["executed"] is False and "T+1" in blocked["reason"]

    # 次日卖出全部可用持仓
    r2 = tr.execute_signal("sig", "600519", "sell", price=11.0, trade_date=_tomorrow())
    assert r2["executed"] is True and r2["order"]["quantity"] == 900
    assert r2["order"]["realized_pnl"] == pytest.approx(900.0)
    s = tr.account_summary("sig")
    assert s["position_count"] == 0 and s["cash"] == pytest.approx(100900.0)
    assert s["realized_pnl"] == pytest.approx(900.0)

    # 无持仓卖出
    tr.create_account("nos", 100000)
    r3 = tr.execute_signal("nos", "600519", "sell", price=10.0)
    assert r3["executed"] is False and "无持仓" in r3["reason"]

    # 预算不足一手
    r4 = tr.execute_signal("nos", "600519", "buy", price=1e9)
    assert r4["executed"] is False and "预算" in r4["reason"]

    # 价格无法获取（异常）
    orig_resolve = tr._resolve_price
    tr._resolve_price = lambda symbol, price: (_ for _ in ()).throw(ValueError("无行情"))
    try:
        r5 = tr.execute_signal("nos", "600519", "buy")
    finally:
        tr._resolve_price = orig_resolve
    assert r5["executed"] is False and "价格" in r5["reason"]

    # 美股按股数取整
    r6 = tr.execute_signal("nos", "NVDA", "buy", price=333.0)
    assert r6["executed"] is True and r6["order"]["quantity"] == 29  # int(9800/333)=29


def test_decide_for_symbol_and_run_signals(monkeypatch):
    import alphalith.backtest as bt
    import alphalith.core as core
    import alphalith.data as data

    bars = [Bar(f"2026-01-{i + 1:02d}", 10, 10.5, 9.5, 10.0, 1000.0) for i in range(10)]
    monkeypatch.setattr(data, "load_history", lambda symbol, days=90: bars)
    plugin = mk.StrategyManifest.from_dict({
        "id": "always_buy_sig", "name": "always", "kind": "plugin",
        "code": 'def decide(bars):\n    return ("buy", 0.8, "always")\n',
    })
    mk.install_strategy(plugin)
    sig = tr.decide_for_symbol("600519", strategy="always_buy_sig")
    assert sig == {"action": "buy", "confidence": 0.8, "reason": "always"}

    monkeypatch.setattr(data, "load_history", lambda symbol, days=90: [])
    empty = tr.decide_for_symbol("600519", strategy="always_buy_sig")
    assert empty["action"] == "hold" and "无历史 K 线" in empty["reason"]

    with pytest.raises(mk.UnknownStrategyError):
        tr.decide_for_symbol("600519", strategy="no_such")

    fake_decision = SimpleNamespace(action="sell", confidence=0.9, reasoning="AI 看空")
    monkeypatch.setattr(core, "analyze", lambda symbol, depth="quick", persist=False: fake_decision)
    ai = tr.decide_for_symbol("600519", strategy="analyze")
    assert ai == {"action": "sell", "confidence": 0.9, "reason": "AI 看空"}

    # run_signals：买入 / hold / 决策异常
    _zero_cfg(trade_size_pct=0.10, max_position_pct=0.5)
    tr.create_account("runner", 100000)

    def fake_decide(symbol, strategy="ma_cross", days=90, llm=None):
        if symbol == "600519":
            return {"action": "buy", "confidence": 0.7, "reason": "sig"}
        if symbol == "0700.HK":
            return {"action": "hold", "confidence": 0.5, "reason": "wait"}
        raise RuntimeError("kaboom")

    monkeypatch.setattr(tr, "decide_for_symbol", fake_decide)
    res = tr.run_signals(
        "runner", ["600519", "0700.HK", "BAD"], strategy="unit",
        price_fn=lambda sym: 10.0,
    )
    assert len(res) == 3
    assert res[0]["action"] == "buy" and res[0]["executed"] is True
    assert res[0]["order"]["quantity"] == 900  # 9800/10 → 900 股（A股 100 整数倍）
    assert res[1]["action"] == "hold" and res[1]["executed"] is False and "hold" in res[1]["reason"]
    assert res[1]["signal_reason"] == "wait"
    assert res[2]["executed"] is False and "决策失败" in res[2]["reason"] and "kaboom" in res[2]["reason"]
    assert tr.run_signals("runner", None) == []
    assert tr.run_signals("runner", []) == []


# ────────────────────────────────────────────────────────────
# WebhookBroker
# ────────────────────────────────────────────────────────────
def test_webhook_broker_submit_and_errors(monkeypatch):
    with pytest.raises(ValueError):
        tr.WebhookBroker("   ")

    captured = {}

    def fake_urlopen(req, timeout=10):
        captured["url"] = req.full_url
        captured["method"] = req.get_method()
        captured["headers"] = {k.lower(): v for k, v in req.headers.items()}
        captured["body"] = json.loads(req.data.decode("utf-8"))
        captured["timeout"] = timeout
        return FakeResp({"ok": True, "order_id": "A1", "status": "filled",
                         "filled_price": "1587.5", "filled_qty": "100",
                         "fee": 5.0, "tax": "0.5", "message": "done"})

    monkeypatch.setattr(tr.urllib.request, "urlopen", fake_urlopen)
    b = tr.WebhookBroker("https://gw.test/order", account="acc1", secret="s3cr3t", timeout=3)
    res = b.submit_order("600519", "buy", 100, limit_price=1580, strategy="ma_cross",
                         reason="信号", account="acc1")
    assert res["ok"] is True and res["status"] == "filled" and res["order_id"] == "A1"
    assert res["filled_price"] == pytest.approx(1587.5) and res["filled_qty"] == 100
    assert res["fee"] == pytest.approx(5.0) and res["tax"] == pytest.approx(0.5)
    assert res["message"] == "done"
    assert captured["url"] == "https://gw.test/order" and captured["method"] == "POST"
    assert captured["headers"]["content-type"] == "application/json"
    assert captured["headers"]["x-alphalith-secret"] == "s3cr3t"
    assert captured["timeout"] == 3
    assert captured["body"] == {
        "symbol": "600519", "side": "buy", "quantity": 100,
        "order_type": "market", "limit_price": 1580.0,
        "account": "acc1", "strategy": "ma_cross", "reason": "信号",
    }

    # 无 secret 时不带鉴权头
    monkeypatch.setattr(tr.urllib.request, "urlopen", lambda req, timeout=10: (
        captured.__setitem__("headers", {k.lower(): v for k, v in req.headers.items()}),
        FakeResp({"ok": True}),
    )[1])
    b2 = tr.WebhookBroker("https://gw.test/order")
    r2 = b2.submit_order("NVDA", "sell", 5)
    assert r2["ok"] is True and r2["status"] == "filled"
    assert "x-alphalith-secret" not in captured["headers"]
    assert r2["message"] == "" and r2["filled_price"] == 0.0

    # 网关业务拒绝
    monkeypatch.setattr(tr.urllib.request, "urlopen", lambda req, timeout=10: FakeResp(
        {"ok": False, "error": "no cash"}))
    r3 = b.submit_order("NVDA", "buy", 1)
    assert r3["ok"] is False and r3["status"] == "rejected" and r3["message"] == "no cash"

    # 网络异常 → 归一化 rejected
    def net_err(req, timeout=10):
        raise urllib.error.URLError("down")

    monkeypatch.setattr(tr.urllib.request, "urlopen", net_err)
    r4 = b.submit_order("NVDA", "buy", 1)
    assert r4["ok"] is False and r4["status"] == "rejected" and "URLError" in r4["error"]
    assert r4["payload"]["symbol"] == "NVDA"

    # 非 JSON 对象响应
    monkeypatch.setattr(tr.urllib.request, "urlopen", lambda req, timeout=10: FakeResp([1, 2]))
    r5 = b.submit_order("NVDA", "buy", 1)
    assert r5["ok"] is False and "JSON 对象" in r5["error"]

    # 空响应体 + 非法数值字段
    monkeypatch.setattr(tr.urllib.request, "urlopen", lambda req, timeout=10: FakeResp(
        {"ok": True, "filled_price": "NaN", "filled_qty": "bad"}))
    r6 = b.submit_order("NVDA", "buy", 1)
    assert r6["ok"] is True and r6["filled_price"] == 0.0 and r6["filled_qty"] == 0.0

    # cancel_order
    monkeypatch.setattr(tr.urllib.request, "urlopen", lambda req, timeout=10: FakeResp({"ok": True}))
    assert b.cancel_order("A1") is True
    monkeypatch.setattr(tr.urllib.request, "urlopen", lambda req, timeout=10: FakeResp({"ok": False}))
    assert b.cancel_order("A1") is False
    monkeypatch.setattr(tr.urllib.request, "urlopen", net_err)
    assert b.cancel_order("A1") is False


# ────────────────────────────────────────────────────────────
# CLI
# ────────────────────────────────────────────────────────────
def _run_cli(capsys, *argv):
    rc = cli.main(list(argv))
    return rc, capsys.readouterr().out


def test_cli_trade_flow(monkeypatch, capsys):
    monkeypatch.setattr(tr, "quote_price", lambda symbol: 10.0)

    rc, out = _run_cli(capsys, "trade", "init", "--account", "demo", "--cash", "50000")
    assert rc == 0 and "账户已就绪" in out and "50,000.00" in out
    rc, out = _run_cli(capsys, "trade", "init", "--account", "demo", "--cash", "99999")
    assert rc == 0 and "50,000.00" in out  # 已存在不重置

    rc, out = _run_cli(capsys, "trade", "summary", "--account", "demo", "--json")
    s = json.loads(out)
    assert rc == 0 and s["cash"] == 50000 and s["initial_cash"] == 50000 and s["equity"] == 50000
    rc, out = _run_cli(capsys, "trade", "summary", "--account", "demo")
    assert rc == 0 and "交易账户：demo" in out and "总权益" in out

    rc, out = _run_cli(capsys, "trade", "buy", "--account", "demo", "--qty", "100")
    assert rc == 1 and "请指定标的代码" in out
    rc, out = _run_cli(capsys, "trade", "buy", "600519", "--account", "demo")
    assert rc == 1 and "--qty" in out
    rc, out = _run_cli(capsys, "trade", "buy", "600519", "--qty", "50", "--price", "10", "--account", "demo")
    assert rc == 1 and "整数倍" in out
    rc, out = _run_cli(capsys, "trade", "buy", "不存在股票", "--qty", "100", "--price", "10", "--account", "demo")
    assert rc == 1 and "❌" in out

    rc, out = _run_cli(capsys, "trade", "buy", "600519", "--qty", "100", "--price", "10",
                       "--account", "demo", "--json")
    order = json.loads(out)
    assert rc == 0 and order["status"] == "filled" and order["symbol"] == "600519.SS"
    rc, out = _run_cli(capsys, "trade", "buy", "600519", "--qty", "100", "--price", "10", "--account", "demo")
    assert rc == 0 and "✅" in out

    rc, out = _run_cli(capsys, "trade", "positions", "--account", "demo", "--json")
    positions = json.loads(out)
    assert rc == 0 and len(positions) == 1 and positions[0]["quantity"] == 200
    rc, out = _run_cli(capsys, "trade", "positions", "--account", "demo")
    assert rc == 0 and "600519.SS" in out

    rc, out = _run_cli(capsys, "trade", "orders", "--account", "demo", "--json")
    orders = json.loads(out)
    assert rc == 0 and len(orders) == 2
    rc, out = _run_cli(capsys, "trade", "orders", "--account", "demo", "--recent", "1")
    assert rc == 0 and out.count("filled") == 1

    # 当日卖出触发 T+1
    rc, out = _run_cli(capsys, "trade", "sell", "600519", "--qty", "100", "--price", "11", "--account", "demo")
    assert rc == 1 and "T+1" in out

    rc, out = _run_cli(capsys, "trade", "config", "--set", "enforce_t1=false")
    assert rc == 0 and "False" in out
    rc, out = _run_cli(capsys, "trade", "sell", "600519", "--qty", "100", "--price", "11", "--account", "demo")
    assert rc == 0 and "✅" in out and "filled" in out

    # 熔断开关
    rc, out = _run_cli(capsys, "trade", "kill", "on")
    assert rc == 0 and "开启" in out
    rc, out = _run_cli(capsys, "trade", "buy", "600519", "--qty", "100", "--price", "10", "--account", "demo")
    assert rc == 1 and "熔断开关" in out
    rc, out = _run_cli(capsys, "trade", "kill")
    assert rc == 0 and "开启" in out  # 缺省 on
    rc, out = _run_cli(capsys, "trade", "kill", "off")
    assert rc == 0 and "关闭" in out

    # 配置
    rc, out = _run_cli(capsys, "trade", "config", "--json")
    cfg = json.loads(out)
    assert rc == 0 and cfg["max_position_pct"] == pytest.approx(0.3)
    rc, out = _run_cli(capsys, "trade", "config", "--set", "max_position_pct=0.2")
    assert rc == 0 and "0.2" in out
    rc, out = _run_cli(capsys, "trade", "config", "--set", "bogus=1")
    assert rc == 1 and "未知配置项" in out
    rc, out = _run_cli(capsys, "trade", "config", "--set", "max_position_pct=2")
    assert rc == 1 and "0 到 1" in out
    rc, out = _run_cli(capsys, "trade", "config", "--set", "noequals")
    assert rc == 1 and "key=value" in out

    # init --force 重置
    rc, out = _run_cli(capsys, "trade", "init", "--account", "demo", "--cash", "20000", "--force")
    assert rc == 0 and "20,000.00" in out
    rc, out = _run_cli(capsys, "trade", "orders", "--account", "demo")
    assert rc == 0 and "暂无订单" in out
    rc, out = _run_cli(capsys, "trade", "positions", "--account", "demo")
    assert rc == 0 and "暂无持仓" in out


def test_cli_trade_run_exits_and_broker(monkeypatch, capsys):
    monkeypatch.setattr(tr, "quote_price", lambda symbol: 10.0)
    tr.create_account("cli", 100000)
    _zero_cfg(trade_size_pct=0.1, max_position_pct=0.5, stop_loss_pct=0.08, take_profit_pct=0.2)

    rc, out = _run_cli(capsys, "trade", "run", "--account", "cli")
    assert rc == 1 and "至少指定一个" in out

    monkeypatch.setattr(tr, "decide_for_symbol", lambda symbol, strategy="ma_cross", days=90, llm=None: {
        "action": "buy", "confidence": 0.75, "reason": "测试信号"})
    rc, out = _run_cli(capsys, "trade", "run", "600519", "--strategy", "unit", "--account", "cli", "--json")
    data = json.loads(out)
    assert rc == 0 and data[0]["action"] == "buy" and data[0]["executed"] is True
    assert data[0]["order"]["quantity"] == 900

    rc, out = _run_cli(capsys, "trade", "run", "0700.HK", "--strategy", "unit", "--account", "cli")
    assert rc == 0 and "buy" in out and "✅" in out

    # exits：无触发
    rc, out = _run_cli(capsys, "trade", "exits", "--account", "cli")
    assert rc == 0 and "未触发" in out

    # exits：止盈触发自动卖出（先把可用数量放开）
    monkeypatch.setattr(tr, "quote_price", lambda symbol: 13.0)  # +30% > 20%
    tr.set_config(enforce_t1=False)
    rc, out = _run_cli(capsys, "trade", "exits", "--account", "cli", "--json")
    res = json.loads(out)
    assert rc == 0 and len(res) == 2 and all(x["trigger"] == "take_profit" for x in res)
    assert all(x["executed"] for x in res)
    rc, out = _run_cli(capsys, "trade", "exits", "--account", "cli")
    assert rc == 0 and "未触发" in out

    # broker-url 分支
    calls = {}

    class FakeBroker:
        def __init__(self, url, account="default", secret=""):
            calls["init"] = (url, account, secret)

        def submit_order(self, symbol, side, quantity, **kw):
            calls["order"] = (symbol, side, quantity, kw)
            return {"ok": True, "order_id": "X1", "status": "filled",
                    "filled_price": 10.0, "filled_qty": quantity, "message": "accepted"}

    monkeypatch.setattr(tr, "WebhookBroker", FakeBroker)
    rc, out = _run_cli(capsys, "trade", "buy", "NVDA", "--qty", "10", "--limit", "9.5",
                       "--broker-url", "http://gw/order", "--secret", "sec",
                       "--account", "cli", "--json")
    res = json.loads(out)
    assert rc == 0 and res["ok"] is True and res["order_id"] == "X1"
    assert calls["init"] == ("http://gw/order", "cli", "sec")
    assert calls["order"][3]["order_type"] == "limit" and calls["order"][3]["limit_price"] == 9.5

    rc, out = _run_cli(capsys, "trade", "buy", "NVDA", "--qty", "10", "--broker-url", "http://gw/order")
    assert rc == 0 and "网关已受理" in out and "X1" in out

    class FailBroker(FakeBroker):
        def submit_order(self, symbol, side, quantity, **kw):
            return {"ok": False, "error": "gateway down"}

    monkeypatch.setattr(tr, "WebhookBroker", FailBroker)
    rc, out = _run_cli(capsys, "trade", "buy", "NVDA", "--qty", "10", "--broker-url", "http://gw/order")
    assert rc == 1 and "网关下单失败" in out and "gateway down" in out
