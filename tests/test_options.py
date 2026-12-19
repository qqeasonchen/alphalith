"""options.py 测试：Yahoo 期权链解析、PCR/ATM IV、crumb 缓存与抓取。"""
from __future__ import annotations

import http.cookiejar
import json
import time

import pytest

from alphalith import options as opts


class _Resp:
    def __init__(self, payload: bytes):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._payload


def _cookie(name="A1", value="v1"):
    return http.cookiejar.Cookie(
        version=0, name=name, value=value, port=None, port_specified=False,
        domain=".yahoo.com", domain_specified=True, domain_initial_dot=True,
        path="/", path_specified=True, secure=True, expires=None,
        discard=False, comment=None, comment_url=None, rest={}, rfc2109=False,
    )


# ── 基础解析 ──
def test_val_helper():
    assert opts._val({"x": {"raw": 1.5, "fmt": "1.5"}}, "x") == 1.5
    assert opts._val({"x": 2.5}, "x") == 2.5
    assert opts._val({}, "x") is None


def test_option_contract_from_yahoo_nested_and_missing():
    raw = {
        "strike": {"raw": 150.0}, "lastPrice": {"raw": 3.2},
        "bid": {"raw": 3.1}, "ask": {"raw": 3.3},
        "volume": {"raw": 120}, "openInterest": {"raw": 4500},
        "impliedVolatility": {"raw": 0.42},
        "inTheMoney": True,
        "expiration": {"fmt": "2026-01-16"},
        "contractSymbol": "NVDA260116C00150000",
    }
    c = opts.OptionContract.from_yahoo(raw)
    assert c.strike == 150.0 and c.last_price == 3.2
    assert c.bid == 3.1 and c.ask == 3.3
    assert c.volume == 120 and c.open_interest == 4500
    assert c.implied_volatility == pytest.approx(0.42)
    assert c.in_the_money is True
    assert c.expiration == "2026-01-16"
    assert c.contract_symbol == "NVDA260116C00150000"

    # 空 dict → 默认值；过期日为裸字符串
    empty = opts.OptionContract.from_yahoo({"expiration": "2026-02-20"})
    assert empty.strike == 0.0 and empty.volume == 0 and empty.open_interest == 0
    assert empty.in_the_money is False
    assert empty.expiration == "2026-02-20"


def _chain():
    calls = [
        opts.OptionContract(strike=140, volume=10, open_interest=100, implied_volatility=0.30),
        opts.OptionContract(strike=150, volume=20, open_interest=200, implied_volatility=0.40),
        opts.OptionContract(strike=155, volume=5, open_interest=50, implied_volatility=0.0),
        opts.OptionContract(strike=160, volume=15, open_interest=150, implied_volatility=0.50),
    ]
    puts = [
        opts.OptionContract(strike=140, volume=30, open_interest=300, implied_volatility=0.35),
        opts.OptionContract(strike=150, volume=30, open_interest=100, implied_volatility=0.45),
    ]
    return opts.OptionChain(
        symbol="NVDA", underlying_price=150.0, expiration_dates=[1767225600, 1769817600],
        calls=calls, puts=puts,
    )


def test_option_chain_metrics():
    ch = _chain()
    assert ch.call_volume == 50
    assert ch.put_volume == 60
    assert ch.put_call_volume_ratio == pytest.approx(1.2)
    assert ch.call_oi == 500
    assert ch.put_oi == 400
    assert ch.put_call_oi_ratio == pytest.approx(0.8)

    # ATM IV：按 |strike - 现价| 排序，取前 3 张（150, 155, 140），忽略 IV<=0 的
    assert ch.atm_iv("call") == pytest.approx((0.40 + 0.30) / 2)
    assert ch.atm_iv("put", window=1) == pytest.approx(0.45)
    # window 覆盖到正 IV 的
    assert ch.atm_iv("call", window=4) == pytest.approx((0.40 + 0.50 + 0.30) / 3)

    s = ch.summary
    assert "NVDA" in s and "PCR(vol) 1.20" in s and "PCR(OI) 0.80" in s
    assert "ATM IV" in s


def test_option_chain_zero_division_and_empty():
    ch = opts.OptionChain(symbol="X")
    assert ch.put_call_volume_ratio == 0.0
    assert ch.put_call_oi_ratio == 0.0
    assert ch.atm_iv() == 0.0
    # 有合约但无现价
    ch2 = opts.OptionChain(symbol="X", calls=[opts.OptionContract(strike=10, implied_volatility=0.2)])
    assert ch2.atm_iv() == 0.0
    # 现价有但 IV 全 0
    ch3 = opts.OptionChain(symbol="X", underlying_price=10.0,
                           calls=[opts.OptionContract(strike=10, implied_volatility=0.0)])
    assert ch3.atm_iv() == 0.0


# ── crumb 缓存 ──
def test_crumb_cache_roundtrip(tmp_path, monkeypatch):
    cache_file = tmp_path / "crumb.json"
    monkeypatch.setattr(opts, "CRUMB_CACHE_FILE", str(cache_file))

    assert opts._load_crumb_cache() is None  # 文件不存在

    cj = http.cookiejar.CookieJar()
    cj.set_cookie(_cookie("c1", "v1"))
    opts._save_crumb_cache("crumb-abc", cj)

    loaded = opts._load_crumb_cache()
    assert loaded is not None
    crumb, cookies = loaded
    assert crumb == "crumb-abc"
    assert cookies == [{"name": "c1", "value": "v1", "domain": ".yahoo.com", "path": "/"}]

    # 过期 → None
    data = json.loads(cache_file.read_text())
    data["ts"] = time.time() - opts.CRUMB_CACHE_TTL - 10
    cache_file.write_text(json.dumps(data))
    assert opts._load_crumb_cache() is None

    # 损坏 JSON → None
    cache_file.write_text("{not json")
    assert opts._load_crumb_cache() is None


# ── 会话建立 ──
def test_ensure_session_from_cache(tmp_path, monkeypatch):
    cache_file = tmp_path / "crumb.json"
    monkeypatch.setattr(opts, "CRUMB_CACHE_FILE", str(cache_file))
    monkeypatch.setattr(opts, "_opener", None)
    monkeypatch.setattr(opts, "_crumb", None)
    monkeypatch.setattr(opts, "_cookiejar", None)

    cj = http.cookiejar.CookieJar()
    cj.set_cookie(_cookie("c2", "v2"))
    opts._save_crumb_cache("cached-crumb", cj)

    opener, crumb = opts._ensure_session()
    assert opener is not None
    assert crumb == "cached-crumb"
    assert opts._crumb == "cached-crumb"
    assert opts._opener is opener
    # 第二次直接命中内存
    opener2, crumb2 = opts._ensure_session()
    assert opener2 is opener and crumb2 == "cached-crumb"

    # 缓存里的 cookie 被恢复进 cookiejar
    assert any(c.name == "c2" for c in opts._cookiejar)


def test_ensure_session_failure_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(opts, "CRUMB_CACHE_FILE", str(tmp_path / "missing.json"))
    monkeypatch.setattr(opts, "_opener", None)
    monkeypatch.setattr(opts, "_crumb", None)
    monkeypatch.setattr(opts, "_cookiejar", None)

    class FakeOpener:
        def __init__(self):
            self.addheaders = []

        def open(self, url, timeout=None):
            raise opts.urllib.error.URLError("offline")

    monkeypatch.setattr(opts.urllib.request, "build_opener",
                        lambda *handlers: FakeOpener())
    assert opts._ensure_session() == (None, None)
    # 失败后不污染全局缓存
    assert opts._opener is None and opts._crumb is None


# ── fetch_option_chain ──
def _chain_payload():
    return {"optionChain": {"result": [{
        "quote": {"regularMarketPrice": 150.5},
        "expirationDates": [1767225600, 1769817600],
        "options": [{
            "calls": [{
                "strike": {"raw": 150.0}, "lastPrice": {"raw": 4.0},
                "bid": {"raw": 3.9}, "ask": {"raw": 4.1},
                "volume": {"raw": 100}, "openInterest": {"raw": 900},
                "impliedVolatility": {"raw": 0.41}, "inTheMoney": True,
                "expiration": {"fmt": "2026-01-16"},
                "contractSymbol": "NVDA260116C00150000",
            }],
            "puts": [{
                "strike": {"raw": 145.0}, "volume": 50,
                "openInterest": 400, "impliedVolatility": 0.44,
            }],
        }],
    }]}}


def test_fetch_option_chain_no_session(monkeypatch):
    monkeypatch.setattr(opts, "_ensure_session", lambda: (None, None))
    assert opts.fetch_option_chain("NVDA") is None


def test_fetch_option_chain_success(monkeypatch):
    urls = []

    class FakeOpener:
        def open(self, url, timeout=None):
            urls.append(url)
            return _Resp(json.dumps(_chain_payload()).encode())

    monkeypatch.setattr(opts, "_ensure_session", lambda: (FakeOpener(), "crumb123"))
    ch = opts.fetch_option_chain("nvda", expiration=1767225600)
    assert ch.symbol == "NVDA"
    assert ch.underlying_price == 150.5
    assert ch.expiration_dates == [1767225600, 1769817600]
    assert len(ch.calls) == 1 and len(ch.puts) == 1
    assert ch.calls[0].strike == 150.0 and ch.calls[0].volume == 100
    assert ch.puts[0].open_interest == 400
    assert ch.call_volume == 100 and ch.put_volume == 50
    assert "crumb=crumb123" in urls[0]
    assert "date=1767225600" in urls[0]
    assert "/nvda?" in urls[0]


def test_fetch_option_chain_empty_and_error(monkeypatch):
    class EmptyOpener:
        def open(self, url, timeout=None):
            return _Resp(b'{"optionChain":{"result":[]}}')

    monkeypatch.setattr(opts, "_ensure_session", lambda: (EmptyOpener(), "c"))
    assert opts.fetch_option_chain("NVDA") is None

    class BadOpener:
        def open(self, url, timeout=None):
            return _Resp(b"not-json")

    monkeypatch.setattr(opts, "_ensure_session", lambda: (BadOpener(), "c"))
    assert opts.fetch_option_chain("NVDA") is None

    # 无 options 字段也应有合理结果（空 calls/puts）
    class NoOptionsOpener:
        def open(self, url, timeout=None):
            return _Resp(b'{"optionChain":{"result":[{"quote":{},"expirationDates":[]}]}}')

    monkeypatch.setattr(opts, "_ensure_session", lambda: (NoOptionsOpener(), "c"))
    ch = opts.fetch_option_chain("NVDA")
    assert ch is not None and ch.calls == [] and ch.puts == []


def test_option_sentiment(monkeypatch):
    ch = _chain()
    monkeypatch.setattr(opts, "fetch_option_chain", lambda sym: ch)
    r = opts.option_sentiment("NVDA")
    assert r["available"] is True
    assert r["symbol"] == "NVDA"
    assert r["underlying_price"] == 150.0
    assert r["put_call_volume_ratio"] == pytest.approx(1.2)
    assert r["put_call_oi_ratio"] == pytest.approx(0.8)
    assert r["atm_iv_call"] == pytest.approx(0.35)
    assert r["atm_iv_put"] == pytest.approx(0.4)
    assert r["call_volume"] == 50 and r["put_volume"] == 60
    assert r["expiration_count"] == 2

    monkeypatch.setattr(opts, "fetch_option_chain", lambda sym: None)
    assert opts.option_sentiment("NVDA") == {"available": False}
