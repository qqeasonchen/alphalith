"""financial_us.py 测试：CIK 映射、filings、XBRL facts、TTM 计算。"""
from __future__ import annotations

import pytest

from alphalith import financial_us as fus


@pytest.fixture(autouse=True)
def _reset_cik_cache(monkeypatch):
    monkeypatch.setattr(fus, "_cik_cache", None)
    yield


# ── Ticker → CIK ──
def test_ticker_to_cik(monkeypatch):
    payload = {
        "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
        "1": {"cik_str": 1045810, "ticker": "NVDA", "title": "NVIDIA CORP"},
    }
    monkeypatch.setattr(fus, "_http_get_json", lambda url: payload)
    r = fus.ticker_to_cik("AAPL")
    assert r == {"ticker": "AAPL", "cik": "0000320193", "company": "Apple Inc."}
    # 大小写/空白不敏感
    assert fus.ticker_to_cik("  nvda ")["cik"] == "0001045810"
    # 不存在 → None
    assert fus.ticker_to_cik("ZZZZ") is None
    # 第二次调用走缓存，不再请求网络
    called = []
    monkeypatch.setattr(fus, "_http_get_json", lambda url: called.append(url) or payload)
    fus.ticker_to_cik("AAPL")
    assert called == []


def test_ticker_to_cik_network_error(monkeypatch):
    import urllib.error

    def boom(url):
        raise urllib.error.URLError("offline")

    monkeypatch.setattr(fus, "_http_get_json", boom)
    assert fus.ticker_to_cik("AAPL") is None
    assert fus._cik_cache is None  # 失败不写缓存


# ── Filings ──
def test_sec_filings_parses_and_filters(monkeypatch):
    data = {
        "name": "Apple Inc.",
        "tickers": ["AAPL"],
        "filings": {"recent": {
            "form": ["10-K", "10-Q", "8-K"],
            "filingDate": ["2026-11-01", "2026-08-01", "2026-07-01"],
            "accessionNumber": ["0000320193-26-000010", "0000320193-26-000020", "0000320193-26-000030"],
            "primaryDocument": ["aapl-10k.htm", "aapl-10q.htm", "aapl-8k.htm"],
            "primaryDocDescription": ["Annual", "Quarterly", "Current"],
        }},
    }
    monkeypatch.setattr(fus, "_http_get_json", lambda url: data)
    r = fus.sec_filings("0000320193")
    assert r["company_name"] == "Apple Inc."
    assert r["ticker"] == "AAPL"
    assert len(r["filings"]) == 3
    f0 = r["filings"][0]
    assert f0["form"] == "10-K" and f0["date"] == "2026-11-01"
    assert f0["url"] == "https://www.sec.gov/Archives/edgar/data/320193/000032019326000010/aapl-10k.htm"

    # 按 form 过滤
    only_k = fus.sec_filings("0000320193", form_type="10-K")
    assert len(only_k["filings"]) == 1 and only_k["filings"][0]["form"] == "10-K"
    # limit
    assert len(fus.sec_filings("0000320193", limit=2)["filings"]) == 2


def test_sec_filings_handles_missing_arrays_and_errors(monkeypatch):
    data = {"name": "X", "tickers": [], "filings": {"recent": {
        "form": ["10-K"], "filingDate": [], "accessionNumber": [],
        "primaryDocument": [], "primaryDocDescription": [],
    }}}
    monkeypatch.setattr(fus, "_http_get_json", lambda url: data)
    r = fus.sec_filings("0000000001")
    assert r["ticker"] == ""
    assert r["filings"][0]["date"] == ""
    assert r["filings"][0]["url"] == ""

    def boom(url):
        raise RuntimeError("down")
    monkeypatch.setattr(fus, "_http_get_json", boom)
    assert fus.sec_filings("0000000001") == {
        "company_name": "", "cik": "0000000001", "filings": [],
    }


# ── XBRL facts ──
FACTS = {
    "entityName": "NVIDIA CORP",
    "facts": {"us-gaap": {
        "Revenues": {
            "label": "Revenues",
            "units": {"USD": [
                {"end": "2025-01-26", "val": 130000, "form": "10-K", "filed": "2025-02-20", "fy": 2025, "fp": "FY"},
                {"end": "2025-04-27", "val": 44000, "form": "10-Q", "filed": "2025-05-25", "fy": 2026, "fp": "Q1"},
                {"end": "2025-03-01", "val": 1, "form": "8-K", "filed": "2025-03-02", "fy": 2026, "fp": "Q1"},
            ]},
        },
        "SharesOutstanding": {
            "label": "Shares Outstanding",
            "units": {"shares": [
                {"end": "2025-01-26", "val": 24000, "form": "10-K", "filed": "2025-02-20", "fy": 2025, "fp": "FY"},
            ]},
        },
        "NoUnits": {"label": "NoUnits", "units": {}},
    }},
}


def test_sec_xbrl_facts_available_metrics(monkeypatch):
    monkeypatch.setattr(fus, "_http_get_json", lambda url: FACTS)
    r = fus.sec_xbrl_facts("0001045810")
    assert r["company"] == "NVIDIA CORP"
    assert r["total_metrics"] == 3
    names = {m["name"]: m for m in r["available_metrics"]}
    assert names["Revenues"]["units"] == ["USD"]
    assert names["SharesOutstanding"]["units"] == ["shares"]


def test_sec_xbrl_facts_metrics_filter_and_tail(monkeypatch):
    monkeypatch.setattr(fus, "_http_get_json", lambda url: FACTS)
    r = fus.sec_xbrl_facts("0001045810",
                           metrics=["Revenues", "SharesOutstanding", "Missing", "NoUnits"])
    rev = r["metrics"]["Revenues"]
    # 8-K 被默认过滤
    assert [x["val"] for x in rev] == [130000, 44000]
    assert rev[0] == {"end": "2025-01-26", "val": 130000, "form": "10-K",
                      "filed": "2025-02-20", "fy": 2025, "fp": "FY"}
    # 无 USD 时取第一个单位
    assert r["metrics"]["SharesOutstanding"][0]["val"] == 24000
    assert r["metrics"]["Missing"] == []
    assert r["metrics"]["NoUnits"] == []

    # tail 截断
    r2 = fus.sec_xbrl_facts("0001045810", metrics=["Revenues"], tail=1)
    assert len(r2["metrics"]["Revenues"]) == 1
    assert r2["metrics"]["Revenues"][0]["val"] == 44000

    # 自定义 form_filter
    r3 = fus.sec_xbrl_facts("0001045810", metrics=["Revenues"], form_filter=("8-K",))
    assert [x["val"] for x in r3["metrics"]["Revenues"]] == [1]


def test_sec_xbrl_facts_error(monkeypatch):
    def boom(url):
        raise RuntimeError("down")
    monkeypatch.setattr(fus, "_http_get_json", boom)
    assert fus.sec_xbrl_facts("0001045810") == {"company": "", "metrics": {}}


# ── TTM 计算 ──
def test_sum_last_n_q_dedupes_and_sorts():
    recs = [
        {"form": "10-Q", "fy": 2026, "fp": "Q1", "val": 10},
        {"form": "10-Q", "fy": 2026, "fp": "Q1", "val": 11},  # 同 (fy,fp) 保留后一条
        {"form": "10-Q", "fy": 2025, "fp": "Q4", "val": 20},
        {"form": "10-Q", "fy": 2026, "fp": "Q2", "val": 30},
        {"form": "10-K", "fy": 2025, "fp": "FY", "val": 999},  # 10-K 不参与
    ]
    assert fus._sum_last_n_q(recs, n=2) == pytest.approx(41.0)  # 11 + 30
    assert fus._sum_last_n_q(recs, n=4) == pytest.approx(61.0)
    assert fus._sum_last_n_q([]) == 0.0


def test_ttm_income():
    assert fus._ttm_income([]) == 0.0
    recs = [
        {"form": "10-K", "val": 100},
        {"form": "10-Q", "val": 30},
    ]
    assert fus._ttm_income(recs) == 100.0  # 优先 10-K
    assert fus._ttm_income([{"form": "10-Q", "val": 30}]) == 30.0
    assert fus._ttm_income([{"form": "8-K", "val": 5}]) == 0.0


def test_ttm_from_filings():
    assert fus._ttm_from_filings([]) == 0.0

    # 无年报 → 用最近季报
    assert fus._ttm_from_filings([{"form": "10-Q", "fy": 2026, "fp": "Q1", "val": 40}]) == 40.0

    # 只有年报
    assert fus._ttm_from_filings([{"form": "10-K", "fy": 2025, "fp": "FY", "val": 100}]) == 100.0

    # 年报 + 新财年 Q1 + 去年同期 Q1 → 100 + 30 - 25 = 105
    recs = [
        {"form": "10-K", "fy": 2025, "fp": "FY", "val": 100},
        {"form": "10-Q", "fy": 2025, "fp": "Q1", "val": 25},
        {"form": "10-Q", "fy": 2026, "fp": "Q1", "val": 30},
    ]
    assert fus._ttm_from_filings(recs) == pytest.approx(105.0)

    # 缺少去年同期 → 退回年报
    recs_no_prior = [
        {"form": "10-K", "fy": 2025, "fp": "FY", "val": 100},
        {"form": "10-Q", "fy": 2026, "fp": "Q2", "val": 30},
    ]
    assert fus._ttm_from_filings(recs_no_prior) == 100.0

    # 季报财年 <= 年报财年 → 退回年报
    recs_old_q = [
        {"form": "10-K", "fy": 2026, "fp": "FY", "val": 100},
        {"form": "10-Q", "fy": 2025, "fp": "Q1", "val": 25},
        {"form": "10-Q", "fy": 2025, "fp": "Q2", "val": 30},
    ]
    assert fus._ttm_from_filings(recs_old_q) == 100.0


def test_latest_val_and_snapshot_summary():
    assert fus._latest_val([]) == 0.0
    assert fus._latest_val([{"val": 1}, {"val": 2}]) == 2.0

    snap = fus.SecSnapshot(
        ticker="NVDA", cik="0001045810", company="NVIDIA CORP",
        revenue_ttm=130e9, net_income_ttm=70e9, eps_diluted_latest=2.94,
    )
    s = snap.summary
    assert "NVIDIA CORP(NVDA)" in s
    assert "营收TTM $130.0B" in s
    assert "净利TTM $70.0B" in s
    assert "摊薄EPS $2.94" in s
    empty = fus.SecSnapshot(ticker="X", cik="1").summary
    assert empty == "(X)"


def test_fetch_us_snapshot(monkeypatch):
    monkeypatch.setattr(fus, "ticker_to_cik", lambda t: {
        "ticker": "NVDA", "cik": "0001045810", "company": "NVIDIA CORP",
    })

    def fake_facts(cik, metrics=None, **kwargs):
        return {"company": "NVIDIA CORP", "metrics": {
            "RevenueFromContractWithCustomerExcludingAssessedTax": [
                {"form": "10-K", "val": 130000, "fy": 2025, "fp": "FY"},
            ],
            "Revenues": [],
            "NetIncomeLoss": [
                {"form": "10-K", "val": 70000, "fy": 2025, "fp": "FY"},
            ],
            "EarningsPerShareDiluted": [
                {"form": "10-K", "val": 2.94, "fy": 2025, "fp": "FY"},
            ],
            "Assets": [{"form": "10-K", "val": 111000}],
            "StockholdersEquity": [{"form": "10-K", "val": 79000}],
            "ResearchAndDevelopmentExpense": [
                {"form": "10-K", "val": 13000, "fy": 2025, "fp": "FY"},
            ],
            "NetCashProvidedByUsedInOperatingActivities": [
                {"form": "10-K", "val": 64000, "fy": 2025, "fp": "FY"},
                {"form": "10-Q", "val": 15000, "fy": 2025, "fp": "Q1"},
                {"form": "10-Q", "val": 20000, "fy": 2026, "fp": "Q1"},
            ],
        }}

    monkeypatch.setattr(fus, "sec_xbrl_facts", fake_facts)
    snap = fus.fetch_us_snapshot("nvda")
    assert snap.ticker == "NVDA"
    assert snap.cik == "0001045810"
    assert snap.company == "NVIDIA CORP"
    assert snap.revenue_ttm == pytest.approx(130000.0)
    assert snap.net_income_ttm == pytest.approx(70000.0)
    assert snap.eps_diluted_latest == pytest.approx(2.94)
    assert snap.assets_latest == 111000.0
    assert snap.equity_latest == 79000.0
    assert snap.rd_expense_ttm == 13000.0
    # 64000 + 20000 - 15000
    assert snap.operating_cash_flow_ttm == pytest.approx(69000.0)
    assert set(snap.history) == {
        "revenue", "net_income", "eps_diluted", "assets",
        "equity", "rd_expense", "operating_cash_flow",
    }


def test_fetch_us_snapshot_no_cik(monkeypatch):
    monkeypatch.setattr(fus, "ticker_to_cik", lambda t: None)
    assert fus.fetch_us_snapshot("NOPE") is None
