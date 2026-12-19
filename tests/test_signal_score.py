"""signal_score.py 五维资金流信号评分测试（纯离线）。"""
import datetime
from types import SimpleNamespace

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


def _seat(side, branch):
    return SimpleNamespace(side=side, branch=branch)


def test_empty_inputs_are_neutral():
    assert score_dragon(None).score == 0.0
    assert score_block_trade([]).score == 0.0
    assert score_northbound("").score == 0.0
    assert score_unlock([]).score == 0.0
    assert score_hotboard([]).score == 0.0


def test_dragon_positive_and_negative():
    inst_buy = [
        _seat("buy", "机构专用"),
        _seat("buy", "机构专用"),
        _seat("buy", "某营业部"),
    ]
    rec = SimpleNamespace(net_buy=6e8, seats=inst_buy)
    sc = score_dragon(rec)
    assert sc.source == "dragon"
    assert sc.score > 0.5

    rec_neg = SimpleNamespace(
        net_buy=-2e8,
        seats=[_seat("sell", "机构专用"), _seat("sell", "机构专用")],
    )
    assert score_dragon(rec_neg).score < -0.5


def test_block_trade_premium_vs_discount():
    trades = [
        SimpleNamespace(premium=6.0, amount=1e9, buyer="机构专用", seller="个人"),
    ]
    assert score_block_trade(trades).score > 0.5
    disc = [
        SimpleNamespace(premium=-6.0, amount=1e9, buyer="个人", seller="机构专用"),
    ]
    assert score_block_trade(disc).score < -0.5
    # 分数夹在 [-1, 1]
    for x in (score_block_trade(trades).score, score_block_trade(disc).score):
        assert -1.0 <= x <= 1.0


def test_northbound_score_range_and_direction():
    inflow = score_northbound("北向资金 6.0亿  近3日 4.0亿", holding_pct=9.0)
    assert inflow.score > 0.5
    outflow = score_northbound("北向资金 -6.0亿  近3日 -4.0亿", holding_pct=0.2)
    assert outflow.score < -0.5
    # 无 "北向资金" 字样也不应抛异常
    assert isinstance(score_northbound("无关文本", 3.0).score, float)


def test_unlock_scores_future_only():
    today = datetime.date.today()
    future = SimpleNamespace(
        unlock_date=today + datetime.timedelta(days=10),
        ratio_of_float=15.0,  # 百分比：占流通 15%
        type="首发",
    )
    past = SimpleNamespace(
        unlock_date=today - datetime.timedelta(days=10),
        ratio_of_float=50.0,
        type="首发",
    )
    assert score_unlock([future]).score == -1.0
    # 只有已过期事件 → 中性
    assert score_unlock([past]).score == 0.0
    small = SimpleNamespace(
        unlock_date=today + datetime.timedelta(days=3),
        ratio_of_float=0.5,  # 占流通 0.5% < 1%
        type="定增",
    )
    assert score_unlock([small]).score == 0.1


def test_hotboard():
    assert score_hotboard(["大涨上榜×18"]).score == 0.3
    assert score_hotboard(["连续三日×14"]).score == 0.5


def test_composite_calculate_and_markdown():
    comp = CompositeSignal(symbol="600519")
    comp.add(SignalScore("dragon", 1.0, "机构大买"))
    comp.add(SignalScore("northbound", -0.5, "流出"))
    comp.calculate()
    # 0.30*1.0 + 0.25*(-0.5) = 0.175 → 处于 neutral 区间
    assert comp.total_score == 0.175
    assert comp.suggestion == "neutral"
    assert -1.0 <= comp.total_score <= 1.0
    md = comp.to_markdown
    assert "资金流信号评分" in md
    assert "dragon" in md


def test_composite_suggestion_thresholds():
    strong = CompositeSignal(symbol="X")
    strong.add(SignalScore("dragon", 1.0, "a"))
    strong.add(SignalScore("block_trade", 1.0, "b"))
    strong.add(SignalScore("northbound", 1.0, "c"))
    strong.calculate()
    assert strong.total_score <= 1.0
    assert strong.suggestion == "strong_buy"

    weak = CompositeSignal(symbol="X")
    weak.add(SignalScore("dragon", -1.0, "a"))
    weak.add(SignalScore("block_trade", -1.0, "b"))
    weak.add(SignalScore("northbound", -1.0, "c"))
    weak.calculate()
    assert weak.total_score >= -1.0
    assert weak.suggestion == "strong_sell"


def test_calculate_signal_score_end_to_end():
    rec = SimpleNamespace(
        net_buy=6e8,
        seats=[_seat("buy", "机构专用"), _seat("buy", "机构专用")],
    )
    trades = [SimpleNamespace(premium=6.0, amount=1e9, buyer="机构专用", seller="个人")]
    sig = calculate_signal_score(
        symbol="600519",
        dragon_rec=rec,
        block_trades=trades,
        nb_summary="北向资金 6.0亿  近3日 4.0亿",
        nb_holding_pct=9.0,
        hot_themes=["连续三日×14"],
    )
    assert sig.symbol == "600519"
    assert len(sig.scores) == 4  # 无 unlock_events
    assert sig.total_score > 0.3
    assert sig.suggestion in ("strong_buy", "buy")
