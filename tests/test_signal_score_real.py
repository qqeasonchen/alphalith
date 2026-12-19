"""signal_score.py 真实数据类回归测试。

此前单测都用 SimpleNamespace 桩（buyer/seller、datetime.date），掩盖了三处与真实数据
不兼容的 bug：
1. score_unlock 拿 str 型 unlock_date 与 datetime.date 比较 → TypeError；
2. score_unlock 阈值按小数写，但 UnlockEvent.ratio_of_float 是百分比；
3. score_block_trade 读 t.buyer/t.seller，真实 BlockTrade 只有 buy_branch/sell_branch；
4. score_hotboard 直接 join 元组列表（data.py 传入 [(关键词, 次数)]）→ TypeError。
本文件全部使用真实 dataclass 验证，并补齐各评分函数的分支覆盖。
"""
from __future__ import annotations

import datetime as _dt

import pytest

from alphalith.block_trade import BlockTrade
from alphalith.dragon import DragonRecord, DragonSeat
from alphalith.signal_score import (
    CompositeSignal,
    SignalScore,
    calculate_signal_score,
    score_block_trade,
    score_dragon,
    score_hotboard,
    score_northbound,
    score_unlock,
)
from alphalith.unlock import UnlockEvent


def _future(days: int, ratio: float, kind: str = "定增") -> UnlockEvent:
    d = (_dt.date.today() + _dt.timedelta(days=days)).strftime("%Y-%m-%d")
    return UnlockEvent("600519", "贵州茅台", d, 1e8, 1.5e9, 0.5, ratio, kind)


def _past(days: int, ratio: float) -> UnlockEvent:
    d = (_dt.date.today() - _dt.timedelta(days=days)).strftime("%Y-%m-%d")
    return UnlockEvent("600519", "贵州茅台", d, 1e8, 1.5e9, 0.5, ratio, "首发")


# ---------------- score_unlock ----------------


def test_score_unlock_real_string_dates():
    ev = _future(10, 6.2)
    sc = score_unlock([ev])
    assert sc.source == "unlock"
    assert sc.score == -0.5  # 5% <= 6.2% < 8%
    assert "占流通6.20%" in sc.detail
    assert sc.raw_value == pytest.approx(6.2)


def test_score_unlock_ignores_past_events_with_string_dates():
    assert score_unlock([_past(1, 20.0)]).score == 0.0
    assert score_unlock([_past(1, 20.0), _future(5, 2.0)]).score == -0.1


@pytest.mark.parametrize("ratio,expected", [
    (0.0, 0.1),
    (0.99, 0.1),
    (1.0, -0.1),
    (2.99, -0.1),
    (3.0, -0.3),
    (4.99, -0.3),
    (5.0, -0.5),
    (7.99, -0.5),
    (8.0, -0.7),
    (9.99, -0.7),
    (10.0, -1.0),
    (35.0, -1.0),
])
def test_score_unlock_percent_boundaries(ratio, expected):
    assert score_unlock([_future(1, ratio)]).score == expected


def test_score_unlock_picks_nearest_future_event():
    near = _future(2, 0.5)
    far = _future(30, 20.0)
    # 顺序打乱也应取最近的那笔
    assert score_unlock([far, near]).score == 0.1
    assert "最近解禁" in score_unlock([far, near]).detail


# ---------------- score_block_trade ----------------


def _bt(premium: float, amount: float = 1e9, buy: str = "某营业部",
        sell: str = "某营业部") -> BlockTrade:
    return BlockTrade(
        code="600519", name="贵州茅台", trade_date="2026-01-10",
        price=100 + premium, close=100, premium=premium,
        volume=1e6, amount=amount, buy_branch=buy, sell_branch=sell,
    )


@pytest.mark.parametrize("premium,expected_sign", [
    (6.0, 1), (3.0, 1), (1.0, 1), (-1.0, -1), (-3.0, -1), (-6.0, -1),
])
def test_score_block_trade_real_dataclass(premium, expected_sign):
    sc = score_block_trade([_bt(premium, amount=0.0)])
    assert sc.source == "block_trade"
    assert (sc.score > 0) if expected_sign > 0 else (sc.score < 0)
    assert -1.0 <= sc.score <= 1.0
    assert sc.raw_value == pytest.approx(premium)
    assert f"平均折溢价 {premium:+.2f}%" in sc.detail


def test_score_block_trade_branch_institution_direction():
    # 买方机构、卖方个人 → +0.2 方向分
    buy_inst = _bt(0.5, amount=1e9, buy="机构专用", sell="个人")
    sell_inst = _bt(0.5, amount=1e9, buy="个人", sell="机构专用")
    fund = _bt(0.5, amount=1e9, buy="某基金公司", sell="个人")
    sc_buy = score_block_trade([buy_inst])
    sc_sell = score_block_trade([sell_inst])
    assert sc_buy.score == pytest.approx(0.3 * 0.7 + 0.15 + 0.2)
    assert sc_sell.score == pytest.approx(0.3 * 0.7 + 0.15 - 0.2)
    # "基金" 也算机构
    assert score_block_trade([fund]).score == pytest.approx(sc_buy.score)
    # 买卖都机构 → 方向分抵消
    both = _bt(0.5, amount=1e9, buy="机构专用", sell="机构专用")
    assert score_block_trade([both]).score == pytest.approx(0.3 * 0.7 + 0.15)


def test_score_block_trade_amount_cap_and_none_premium():
    huge = _bt(0.0, amount=5e9)
    assert score_block_trade([huge]).score == pytest.approx(-0.2 * 0.7 + 0.3)  # 金额封顶 0.3
    t = _bt(0.0, amount=0.0)
    t.premium = None
    sc = score_block_trade([t])
    assert sc.raw_value == pytest.approx(0.0)  # 无有效 premium → 平均 0
    assert sc.score == pytest.approx(-0.2 * 0.7)


# ---------------- score_dragon ----------------


def _dragon(net_buy: float, seats: list[DragonSeat]) -> DragonRecord:
    return DragonRecord(
        code="600519", name="贵州茅台", trade_date="2026-01-10", reason="涨幅",
        close=1587, change_pct=10.0, turnover=1e9, net_buy=net_buy,
        buy_amount=1e9, sell_amount=1e9, seats=seats,
    )


@pytest.mark.parametrize("net_buy,expected_buy_score", [
    (6e8, 1.0), (2e8, 0.6), (8e7, 0.3), (1e7, 0.1),
    (-1e7, -0.2), (-8e7, -0.5), (-2e8, -1.0),
])
def test_score_dragon_net_buy_thresholds(net_buy, expected_buy_score):
    # 无席位 → inst_ratio = 0 → inst_score = -0.3
    sc = score_dragon(_dragon(net_buy, []))
    assert sc.score == pytest.approx(round(expected_buy_score * 0.6 + (-0.3) * 0.4, 2))


def test_score_dragon_institution_ratio_branches():
    # 2 买席位全机构 + 0 卖 → inst_ratio = 1.0 > 0.6 → inst_score 1.0
    seats_hi = [DragonSeat(1, "buy", "机构专用", 1e8, 1e8),
                DragonSeat(2, "buy", "机构专用", 1e8, 1e8)]
    # 1/2 买机构 + 1 卖全机构 → 0.5 - 1.0 = -0.5 → inst_score -0.6
    seats_neg = [DragonSeat(1, "buy", "机构专用", 1e8, 1e8),
                 DragonSeat(2, "buy", "某游资", 1e8, 1e8),
                 DragonSeat(3, "sell", "机构专用", 1e8, -1e8)]
    sc_hi = score_dragon(_dragon(0, seats_hi))
    assert sc_hi.score == pytest.approx(round((-0.2) * 0.6 + 1.0 * 0.4, 2))
    assert "机构买2/2" in sc_hi.detail
    sc_neg = score_dragon(_dragon(0, seats_neg))
    assert sc_neg.score == pytest.approx(round((-0.2) * 0.6 + (-0.6) * 0.4, 2))
    assert "机构买1/2" in sc_neg.detail and "机构卖1/1" in sc_neg.detail

    # 0.25 → inst_score 0.2
    seats_mid = [DragonSeat(1, "buy", "机构专用", 1e8, 1e8),
                 DragonSeat(2, "buy", "某游资", 1e8, 1e8),
                 DragonSeat(3, "buy", "某游资", 1e8, 1e8),
                 DragonSeat(4, "buy", "某游资", 1e8, 1e8)]
    sc_mid = score_dragon(_dragon(0, seats_mid))
    assert sc_mid.score == pytest.approx(round((-0.2) * 0.6 + 0.2 * 0.4, 2))

    # 0.5 → inst_score 0.5（>0.3）
    seats_pos = [DragonSeat(1, "buy", "机构专用", 1e8, 1e8),
                 DragonSeat(2, "buy", "某游资", 1e8, 1e8)]
    assert score_dragon(_dragon(0, seats_pos)).score == pytest.approx(round(-0.12 + 0.5 * 0.4, 2))
    seats_slight_neg = [DragonSeat(1, "buy", "机构专用", 1e8, 1e8),
                        DragonSeat(2, "sell", "机构专用", 1e8, -1e8)]
    # inst_ratio = 1.0 - 1.0 = 0.0 → -0.3
    assert score_dragon(_dragon(0, seats_slight_neg)).score == pytest.approx(round(-0.12 - 0.12, 2))

    # 无买方席位、卖方 1 机构 → inst_ratio = -1.0 → inst_score -1.0
    seats_very_neg = [DragonSeat(1, "sell", "机构专用", 1e8, -1e8)]
    assert score_dragon(_dragon(0, seats_very_neg)).score == pytest.approx(round(-0.12 - 0.4, 2))


# ---------------- score_northbound ----------------


@pytest.mark.parametrize("summary,holding,expected", [
    ("北向资金 6.0亿 近3日 4.0亿", 9.0, 0.5 * 1.0 + 0.3 * 0.5 + 0.2 * 1.0),
    ("北向资金 2.0亿 近3日 1.0亿", 6.0, 0.5 * 0.6 + 0.3 * 0.3 + 0.2 * 0.6),
    ("北向资金 0.5亿 近3日 -1.0亿", 4.0, 0.5 * 0.3 + 0.3 * (-0.3) + 0.2 * 0.3),
    ("北向资金 -0.5亿 近3日 -4.0亿", 2.0, 0.5 * (-0.2) + 0.3 * (-0.5) + 0.2 * 0.0),
    ("北向资金 -2.0亿", 0.8, 0.5 * (-0.5) + 0.3 * 0.0 + 0.2 * (-0.2)),
    ("北向资金 -8.0亿", 0.2, 0.5 * (-1.0) + 0.0 + 0.2 * (-0.5)),
])
def test_score_northbound_branches(summary, holding, expected):
    sc = score_northbound(summary, holding)
    assert sc.source == "northbound"
    assert sc.score == pytest.approx(round(expected, 2))
    assert f"持股{holding:.2f}%" in sc.detail


def test_score_northbound_real_summarize_format_with_junzhi():
    # 真实 summarize_market_for_agent 输出格式：近5日均值 +xx亿/持续流入
    s = "🔴 北向资金+10.00亿 (沪+4.00 深+6.00) @ 2026-01-10 | 近5日均值 +7.00亿/持续流入"
    sc = score_northbound(s, 6.5)
    # day=10亿 → 1.0; trend=7亿 → 0.5; holding 6.5 → 0.6
    assert sc.score == pytest.approx(round(0.5 * 1.0 + 0.3 * 0.5 + 0.2 * 0.6, 2))
    assert sc.raw_value == pytest.approx(10.0 * 1e8)


def test_score_northbound_day_amt_raw_value_present_and_unmatched():
    sc = score_northbound("北向资金 +0.50亿", 2.0)
    assert sc.raw_value == pytest.approx(0.5e8)
    sc2 = score_northbound("北向资金数据缺失", 2.0)
    assert sc2.score == pytest.approx(0.0)
    assert sc2.raw_value == 0.0


# ---------------- score_hotboard ----------------


def test_score_hotboard_accepts_tuples_and_strings():
    assert score_hotboard(["大涨上榜×18"]).score == 0.3
    assert score_hotboard([("连续三日", 14)]).score == 0.5
    assert score_hotboard([("换手率", 2), ("连续三日", 14)]).score == 0.5
    sc = score_hotboard([("换手率", 2), ("ST", 1)])
    assert "换手率×2, ST×1" in sc.detail
    # 非字符串/元组兜底
    assert score_hotboard([123]).score == 0.3
    assert score_hotboard([("持续上榜", 5)]).score == 0.5
    # 超过 3 个只展示前 3
    many = [f"热点{i}" for i in range(5)]
    assert score_hotboard(many).detail == "热点归因: 热点0, 热点1, 热点2"


# ---------------- calculate_signal_score 真实数据类型端到端 ----------------


def test_calculate_signal_score_with_real_dataclasses_and_tuples():
    now = _dt.date.today()
    rec = _dragon(6e8, [DragonSeat(1, "buy", "机构专用", 1e8, 1e8)])
    trades = [_bt(6.0, amount=1e9, buy="机构专用", sell="个人")]
    ev = _future(5, 3.5)
    nb = "🔴 北向资金+10.00亿 (沪+5.00 深+5.00) @ 2026-01-10 | 近5日均值 +6.00亿/持续流入"
    sig = calculate_signal_score(
        symbol="600519",
        dragon_rec=rec,
        block_trades=trades,
        nb_summary=nb,
        nb_holding_pct=9.0,
        unlock_events=[ev],
        hot_themes=[("换手率", 2)],
    )
    assert sig.symbol == "600519"
    assert len(sig.scores) == 5
    assert {s.source for s in sig.scores} == {
        "dragon", "block_trade", "northbound", "unlock", "hotboard"
    }
    assert -1.0 <= sig.total_score <= 1.0
    assert sig.suggestion in ("strong_buy", "buy", "neutral", "sell", "strong_sell")
    md = sig.to_markdown
    assert "### 📊 资金流信号评分" in md
    assert "unlock" in md and "hotboard" in md
    # 每维度明细都带 emoji
    assert "🟢" in md


def test_calculate_signal_score_with_only_hot_themes():
    sig = calculate_signal_score(symbol="000001", hot_themes=[("连续三日", 10)])
    assert len(sig.scores) == 1
    assert sig.total_score == pytest.approx(0.05 * 0.5)  # hotboard 权重 5%


# ---------------- CompositeSignal ----------------


def test_composite_all_suggestion_branches_and_unknown_source():
    buy = CompositeSignal(symbol="X")
    buy.add(SignalScore("dragon", 1.0, "a"))  # 0.30 → buy
    buy.calculate()
    assert buy.total_score == pytest.approx(0.30)
    assert buy.suggestion == "buy"
    assert "buy" in buy.summary.lower() or "BUY" in buy.summary

    sell = CompositeSignal(symbol="X")
    sell.add(SignalScore("dragon", -1.0, "a"))  # -0.30 → sell
    sell.calculate()
    assert sell.suggestion == "sell"

    neutral = CompositeSignal(symbol="X")
    neutral.add(SignalScore("unknown", 1.0, "u"))  # 未知源权重 0.1
    neutral.add(SignalScore("dragon", 0.0, "z"))
    neutral.calculate()
    assert neutral.total_score == pytest.approx(0.1)
    assert neutral.suggestion == "neutral"
    assert "⚪" in neutral.to_markdown  # 零分用白点


def test_composite_markdown_negative_score():
    c = CompositeSignal(symbol="X")
    c.add(SignalScore("block_trade", -1.0, "折价出货"))
    c.calculate()
    md = c.to_markdown
    assert "🔴 block_trade" in md
    assert "-0.25" in md
    assert "SELL" in md
