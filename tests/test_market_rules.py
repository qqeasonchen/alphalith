"""market.py 市场识别 + rules 三市场规则引擎单元测试（纯离线）。"""
import pytest

from alphalith.market import Market, UnknownSymbolError, detect_market
from alphalith.rules import (
    AStockRules,
    HKStockRules,
    USStockRules,
    get_rules,
)


# ─────────────────────── detect_market ───────────────────────
@pytest.mark.parametrize(
    "raw,expected_market,expected_symbol",
    [
        ("600519", Market.A_STOCK, "600519.SS"),
        ("600519.SH", Market.A_STOCK, "600519.SS"),
        ("600519.SS", Market.A_STOCK, "600519.SS"),
        ("000001", Market.A_STOCK, "000001.SZ"),
        ("300750", Market.A_STOCK, "300750.SZ"),
        ("688256", Market.A_STOCK, "688256.SS"),
        ("430047", Market.A_STOCK, "430047.BJ"),
        ("00700", Market.HK_STOCK, "0700.HK"),
        ("0700.HK", Market.HK_STOCK, "0700.HK"),
        ("700", Market.HK_STOCK, "0700.HK"),
        ("NVDA", Market.US_STOCK, "NASDAQ:NVDA"),
        ("nasdaq:aapl", Market.US_STOCK, "NASDAQ:AAPL"),
        ("NYSE:IBM", Market.US_STOCK, "NYSE:IBM"),
        ("茅台", Market.A_STOCK, "600519.SS"),
        ("贵州茅台", Market.A_STOCK, "600519.SS"),
        ("腾讯", Market.HK_STOCK, "0700.HK"),
        ("英伟达", Market.US_STOCK, "NASDAQ:NVDA"),
    ],
)
def test_detect_market(raw, expected_market, expected_symbol):
    m, s = detect_market(raw)
    assert (m, s) == (expected_market, expected_symbol)


def test_unknown_chinese_name_raises():
    with pytest.raises(UnknownSymbolError) as ei:
        detect_market("完全不存在的公司名")
    assert "无法识别中文标的" in str(ei.value)


def test_detect_market_strips_whitespace():
    assert detect_market("  600519  ") == (Market.A_STOCK, "600519.SS")


# ─────────────────────── A 股规则 ───────────────────────
def test_a_stock_round_lot():
    r = get_rules(Market.A_STOCK)
    assert isinstance(r, AStockRules)
    assert r.round_lot("600519.SS", 150) == 100
    assert r.round_lot("600519.SS", 99) == 0
    assert r.round_lot("600519.SS", 1000) == 1000


def test_a_stock_price_limit():
    assert AStockRules.price_limit_pct("600519.SS") == 0.10
    assert AStockRules.price_limit_pct("300750.SZ") == 0.20
    assert AStockRules.price_limit_pct("688256.SS") == 0.20
    assert AStockRules.price_limit_pct("600519.SS*ST") == 0.05


def test_a_stock_fees():
    r = get_rules(Market.A_STOCK)
    assert r.currency == "CNY"
    buy = r.calc_fee(100_000, "buy", 100)
    sell = r.calc_fee(100_000, "sell", 100)
    assert buy.stamp_tax == 0.0
    assert sell.stamp_tax == pytest.approx(50.0)      # 万五
    assert buy.commission == pytest.approx(25.0)      # 万 2.5
    assert buy.commission >= 5.0
    assert r.calc_fee(1_000, "buy").commission == 5.0  # 最低 5 元
    assert sell.total > buy.total
    assert sell.total == pytest.approx(76.0)


def test_a_stock_warnings():
    r = get_rules(Market.A_STOCK)
    ws = r.warnings("600519.SS", price=110.0, prev_close=100.0)
    assert any("T+1" in w for w in ws)
    # 110 已触及 +10% 涨停 → 应提示接近涨停
    assert any("接近涨停" in w for w in ws)


# ─────────────────────── 港股规则 ───────────────────────
def test_hk_rules():
    r = get_rules(Market.HK_STOCK)
    assert isinstance(r, HKStockRules)
    assert r.currency == "HKD"
    assert r.round_lot("0700.HK", 250) == 200     # 每手 100
    assert r.round_lot("0005.HK", 1000) == 800    # 每手 400
    assert r.round_lot("9999.HK", 150) == 100     # 默认每手 100
    fee = r.calc_fee(100_000, "buy", 100)
    assert fee.commission == pytest.approx(50.0)  # 最低 50 港元
    assert fee.stamp_tax == pytest.approx(100.0)  # 双边千一
    big = r.calc_fee(1_000_000, "buy", 100)
    assert big.commission == pytest.approx(300.0)
    assert "trading_fee" in fee.other and "sfc_levy" in fee.other
    ws = r.warnings("0700.HK", 300.0)
    assert any("T+0" in w for w in ws)
    assert any("每手" in w for w in ws)


# ─────────────────────── 美股规则 ───────────────────────
def test_us_rules():
    r = get_rules(Market.US_STOCK)
    assert isinstance(r, USStockRules)
    assert r.currency == "USD"
    assert r.round_lot("NASDAQ:NVDA", 7) == 7     # 1 股起
    buy = r.calc_fee(10_000, "buy", 10)
    sell = r.calc_fee(10_000, "sell", 10)
    assert buy.sec_fee == 0.0 and sell.sec_fee > 0
    assert "finra_taf" in sell.other
    assert any("1 股起买" in w for w in r.warnings("NASDAQ:NVDA", 100.0))
