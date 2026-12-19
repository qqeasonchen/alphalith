"""financial.py 基本面测试（三市场解析、降级链、SEC 增强）。"""
from __future__ import annotations

import json
import sys
import types

import pytest

from alphalith import financial as fin
from alphalith.financial_us import SecSnapshot
from alphalith.market import Market


def _parts(n=60):
    p = ["0"] * n
    return p


# ── 展示字符串 ──
def test_summary_and_note():
    f = fin.Financials(
        symbol="600519.SS", name="贵州茅台", pe=22.5, pb=8.1, roe=30.2,
        market_cap=20000, eps=60.1, revenue_growth=12.3, dividend_yield=1.8,
        source="eastmoney",
    )
    s = f.summary
    assert "贵州茅台(600519.SS)" in s
    assert "PE 22.5" in s and "PB 8.10" in s and "ROE 30.2%" in s
    assert "市值 20000亿" in s and "EPS 60.10" in s
    assert "营收增长 +12.3%" in s and "股息率 1.80%" in s

    note = f.note
    assert "贵州茅台" in note and "PE:22.5" in note and "PB:8.10" in note
    assert "ROE:30.2%" in note and "市值:20000亿" in note and "EPS:60.10" in note
    assert "源:eastmoney" in note


def test_summary_and_note_missing_data():
    f = fin.Financials(symbol="600000.SS", name="浦发银行")
    assert f.summary.endswith("(数据缺失)")
    assert "PE:N/A" in f.note and "PB:N/A" in f.note

    empty = fin.Financials(symbol="X", name="")
    assert empty.note == "基本面数据缺失"
    assert empty.summary == "(X) (数据缺失)"


# ── yfinance 抓取 ──
def test_fetch_yfinance_info_with_fake_module(monkeypatch):
    fake = types.ModuleType("yfinance")

    class FakeTicker:
        def __init__(self, ticker):
            self.ticker = ticker
            self.info = {"regularMarketPrice": 100.0, "shortName": "Fake"}

    fake.Ticker = FakeTicker
    monkeypatch.setitem(sys.modules, "yfinance", fake)
    info = fin._fetch_yfinance_info("FAKE")
    assert info["shortName"] == "Fake"

    # regularMarketPrice 缺失 → None
    class NoPriceTicker:
        def __init__(self, ticker):
            self.info = {"regularMarketPrice": None}
    fake.Ticker = NoPriceTicker
    assert fin._fetch_yfinance_info("FAKE") is None

    # 构造异常 → None
    class BoomTicker:
        def __init__(self, ticker):
            raise RuntimeError("no network")
    fake.Ticker = BoomTicker
    assert fin._fetch_yfinance_info("FAKE") is None


# ── 东财 A 股抓取 ──
class _Resp:
    def __init__(self, data):
        self._data = data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return json.dumps(self._data).encode()


def test_fetch_eastmoney_a(monkeypatch):
    from alphalith import financial as mod
    captured = {}

    def fake_urlopen(req, timeout=10):
        captured["url"] = req.full_url
        return _Resp({"data": {"f58": "贵州茅台", "f9": 22.5}})

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    data = mod._fetch_eastmoney_a("600519")
    assert data["f58"] == "贵州茅台"
    assert "1.600519" in captured["url"]

    mod._fetch_eastmoney_a("000001")
    assert "0.000001" in captured["url"]

    def boom(*a, **k):
        raise OSError("down")
    monkeypatch.setattr(mod.urllib.request, "urlopen", boom)
    assert mod._fetch_eastmoney_a("600519") is None


# ── 腾讯基本面抓取 ──
def test_fetch_tencent_fundamental(monkeypatch):
    from alphalith import data as data_mod
    seen = []

    def fake_qt_parts(url, marker):
        seen.append((url, marker))
        p = _parts(60)
        p[1] = "贵州茅台"
        return p

    monkeypatch.setattr(data_mod, "_qt_parts", fake_qt_parts)
    r = fin._fetch_tencent_fundamental("600519", Market.A_STOCK)
    assert r["name"] == "贵州茅台"
    assert "sh600519" in seen[-1][0]
    assert seen[-1][1] == "v_sh600519"

    fin._fetch_tencent_fundamental("000001", Market.A_STOCK)
    assert "sz000001" in seen[-1][0]

    fin._fetch_tencent_fundamental("0700", Market.HK_STOCK)
    assert "r_hk00700" in seen[-1][0]

    assert fin._fetch_tencent_fundamental("NVDA", Market.US_STOCK) is None

    monkeypatch.setattr(data_mod, "_qt_parts", lambda url, marker: ["1", "2"])
    assert fin._fetch_tencent_fundamental("600519", Market.A_STOCK) is None


# ── SEC 增强 / 兜底 ──
def _fake_snapshot():
    return SecSnapshot(
        ticker="NVDA", cik="0001045810", company="NVIDIA CORP",
        revenue_ttm=100e9, net_income_ttm=50e9, eps_diluted_latest=2.5,
        assets_latest=120e9, equity_latest=80e9, rd_expense_ttm=10e9,
        operating_cash_flow_ttm=60e9,
    )


def test_enrich_with_sec_fills_gaps(monkeypatch):
    from alphalith import financial_us as fus
    monkeypatch.setattr(fus, "fetch_us_snapshot", lambda t: _fake_snapshot())
    f = fin.Financials(symbol="NASDAQ:NVDA", source="yfinance")
    fin._enrich_with_sec(f, "NVDA")
    assert f.eps == 2.5
    assert f.name == "NVIDIA CORP"
    assert f.source == "yfinance+SEC"
    assert f.raw_metrics["sec_revenue_ttm"] == 100e9
    assert f.raw_metrics["sec_net_income_ttm"] == 50e9
    assert f.raw_metrics["sec_assets"] == 120e9
    assert f.raw_metrics["sec_equity"] == 80e9
    assert f.raw_metrics["sec_rd_ttm"] == 10e9
    assert f.raw_metrics["sec_ocf_ttm"] == 60e9
    assert f.raw_metrics["sec_cik"] == "0001045810"

    # 已有值不被覆盖
    f2 = fin.Financials(symbol="NASDAQ:NVDA", name="已有名", eps=9.9, source="")
    fin._enrich_with_sec(f2, "NVDA")
    assert f2.eps == 9.9 and f2.name == "已有名"
    assert f2.source == "SEC"

    # snapshot None → 无变化
    monkeypatch.setattr(fus, "fetch_us_snapshot", lambda t: None)
    f3 = fin.Financials(symbol="NASDAQ:NVDA", source="yfinance")
    fin._enrich_with_sec(f3, "NVDA")
    assert f3.source == "yfinance" and f3.raw_metrics == {}


def test_build_from_sec_only(monkeypatch):
    from alphalith import financial_us as fus
    monkeypatch.setattr(fus, "fetch_us_snapshot", lambda t: _fake_snapshot())
    f = fin._build_from_sec_only("NVDA", "NASDAQ:NVDA")
    assert f.symbol == "NASDAQ:NVDA"
    assert f.name == "NVIDIA CORP"
    assert f.eps == 2.5
    assert f.source == "SEC"
    assert f.raw_metrics["sec_cik"] == "0001045810"

    monkeypatch.setattr(fus, "fetch_us_snapshot", lambda t: None)
    f2 = fin._build_from_sec_only("NVDA", "NASDAQ:NVDA")
    assert f2.source == "none" and f2.name == "NVDA"


# ── load_financials 路由 ──
def test_load_financials_us_yfinance(monkeypatch):
    info = {
        "shortName": "NVIDIA Corp", "trailingPE": 35.0, "priceToBook": 12.0,
        "returnOnEquity": 0.45, "marketCap": 2.5e12, "revenueGrowth": 0.30,
        "profitMargins": 0.55, "dividendYield": 0.0003, "debtToEquity": 20.0,
        "trailingEps": 2.5, "bookValue": 10.0, "sector": "Tech", "industry": "Semis",
    }
    monkeypatch.setattr(fin, "_fetch_yfinance_info", lambda t: info)
    called = {}
    monkeypatch.setattr(fin, "_enrich_with_sec",
                        lambda f, ticker: called.setdefault("ticker", ticker))
    f = fin.load_financials("NVDA")
    assert f.symbol == "NASDAQ:NVDA"
    assert f.name == "NVIDIA Corp"
    assert f.pe == 35.0
    assert f.pb == 12.0
    assert f.roe == pytest.approx(45.0)
    assert f.market_cap == pytest.approx(25000.0)
    assert f.revenue_growth == pytest.approx(30.0)
    assert f.profit_margin == pytest.approx(55.0)
    assert f.dividend_yield == pytest.approx(0.03)
    assert f.debt_ratio == 20.0
    assert f.eps == 2.5 and f.bvps == 10.0
    assert f.source == "yfinance"
    assert f.raw_metrics["sector"] == "Tech"
    assert called["ticker"] == "NVDA"


def test_load_financials_us_missing_fields_and_sec_fallback(monkeypatch):
    # yfinance 返回极简 info（大量 None）
    monkeypatch.setattr(fin, "_fetch_yfinance_info",
                        lambda t: {"regularMarketPrice": 1.0})
    monkeypatch.setattr(fin, "_enrich_with_sec", lambda f, ticker: None)
    f = fin.load_financials("AAPL")
    assert f.name == "AAPL"  # 无 shortName/longName → 用 ticker
    assert f.pe == 0.0 and f.roe == 0.0 and f.eps == 0.0

    # yfinance 失败 → SEC 兜底
    monkeypatch.setattr(fin, "_fetch_yfinance_info", lambda t: None)
    called = {}

    def fake_sec_only(ticker, normalized):
        called["args"] = (ticker, normalized)
        return fin.Financials(symbol=normalized, name="SEC CO", source="SEC")

    monkeypatch.setattr(fin, "_build_from_sec_only", fake_sec_only)
    f2 = fin.load_financials("NVDA")
    assert f2.source == "SEC"
    assert called["args"] == ("NVDA", "NASDAQ:NVDA")


def test_load_financials_a_share_eastmoney(monkeypatch):
    em = {"f58": "贵州茅台", "f9": 22.5, "f23": 8.1, "f37": 30.0,
          "f20": 2_000_000_000_000, "f43": 60.5}
    monkeypatch.setattr(fin, "_fetch_eastmoney_a", lambda code: em)
    f = fin.load_financials("600519")
    assert f.symbol == "600519.SS"
    assert f.name == "贵州茅台"
    assert f.pe == 22.5 and f.pb == 8.1 and f.roe == 30.0
    assert f.market_cap == pytest.approx(20000.0)
    assert f.eps == 60.5
    assert f.source == "eastmoney"


def test_load_financials_a_share_eastmoney_bad_values(monkeypatch):
    em = {"f58": "测试股", "f9": "-", "f23": None, "f37": "N/A",
          "f20": "bad", "f43": ""}
    monkeypatch.setattr(fin, "_fetch_eastmoney_a", lambda code: em)
    f = fin.load_financials("000001")
    assert f.name == "测试股"
    assert f.pe == 0.0 and f.pb == 0.0 and f.roe == 0.0
    assert f.market_cap == 0.0 and f.eps == 0.0


def test_load_financials_a_share_tencent_fallback(monkeypatch):
    monkeypatch.setattr(fin, "_fetch_eastmoney_a", lambda code: None)
    p = _parts(60)
    p[1] = "贵州茅台"
    p[52] = "22.5"    # PE
    p[46] = "8.1"     # PB
    p[39] = "30.0"    # ROE
    p[45] = "20000"   # 总市值
    monkeypatch.setattr(fin, "_fetch_tencent_fundamental",
                        lambda code, market: {"name": "贵州茅台", "parts": p})
    f = fin.load_financials("600519")
    assert f.source == "tencent"
    assert f.name == "贵州茅台"
    assert f.pe == 22.5 and f.pb == 8.1 and f.roe == 30.0
    assert f.market_cap == 20000.0

    # "0.00" 视为缺失
    p2 = _parts(60)
    p2[1] = "零值股"
    p2[52] = "0.00"
    p2[46] = ""
    p2[39] = "0.00"
    p2[45] = ""
    monkeypatch.setattr(fin, "_fetch_tencent_fundamental",
                        lambda code, market: {"name": "零值股", "parts": p2})
    f2 = fin.load_financials("600519")
    assert f2.pe == 0.0 and f2.pb == 0.0 and f2.roe == 0.0 and f2.market_cap == 0.0


def test_load_financials_a_share_no_data(monkeypatch):
    monkeypatch.setattr(fin, "_fetch_eastmoney_a", lambda code: None)
    monkeypatch.setattr(fin, "_fetch_tencent_fundamental", lambda code, market: None)
    f = fin.load_financials("600519")
    assert f.symbol == "600519.SS"
    assert f.name == "600519"
    assert f.source == "none"


def test_load_financials_hk(monkeypatch):
    p = _parts(60)
    p[1] = "腾讯控股"
    p[39] = "18.5"     # PE（港股用 39）
    p[44] = "35000"    # 市值
    monkeypatch.setattr(fin, "_fetch_tencent_fundamental",
                        lambda code, market: {"name": "腾讯控股", "parts": p})
    f = fin.load_financials("0700.HK")
    assert f.symbol == "0700.HK"
    assert f.name == "腾讯控股"
    assert f.pe == 18.5
    assert f.market_cap == 35000.0
    assert f.source == "tencent"

    monkeypatch.setattr(fin, "_fetch_tencent_fundamental", lambda code, market: None)
    f2 = fin.load_financials("0700.HK")
    assert f2.source == "none"
    assert f2.name == "0700"
