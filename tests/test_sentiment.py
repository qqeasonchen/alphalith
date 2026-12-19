"""sentiment.py 测试：解析器、数据源聚合、自定义源、LLM/关键词兜底。"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from alphalith import sentiment as st


class FakeResp:
    def __init__(self, body):
        self._body = body.encode("utf-8") if isinstance(body, str) else body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._body


def _patch_urlopen(monkeypatch, body, captured=None):
    def fake_urlopen(req, timeout=10):
        if captured is not None:
            captured.append(req.full_url)
        return FakeResp(body)
    monkeypatch.setattr(st.urllib.request, "urlopen", fake_urlopen)


# ── 元数据 ──
def test_source_meta_covers_default_enabled():
    assert set(st.DEFAULT_ENABLED_SOURCES).issubset(set(st.SOURCE_META))
    for code, meta in st.SOURCE_META.items():
        assert meta["name"] and meta["icon"] and meta["coverage"]


# ── 符号映射 ──
@pytest.mark.parametrize("raw,expected", [
    ("600519", "600519.SS"),
    ("000001", "000001.SZ"),
    ("300750", "300750.SZ"),
    ("830799", "830799.BJ"),
    ("0700.HK", "0700.HK"),
    ("700.HK", "0700.HK"),
    ("AAPL", "AAPL"),
])
def test_resolve_yahoo_symbol(raw, expected):
    assert st._resolve_yahoo_symbol(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("600519", ("SHA", "600519", "1")),
    ("000001", ("SZA", "000001", "0")),
    ("430047", ("BJA", "430047", "0")),
    ("0700.HK", ("HK", "0700", "116")),
    ("NVDA", ("US", "NVDA", "105")),
])
def test_parse_market_info(raw, expected):
    assert st._parse_market_info(raw) == expected


# ── 关键词情绪 ──
def test_keyword_sentiment():
    sent, score = st._keyword_sentiment("大涨 涨停 利好 回购")
    assert sent == "bullish"
    assert score == 50 + 4 * 10

    sent, score = st._keyword_sentiment("暴雷 亏损 下跌 退市")
    assert sent == "bearish"
    assert score == 50 - 4 * 10

    assert st._keyword_sentiment("公司正常召开年度股东大会") == ("neutral", 50)

    # 多空关键词数量相同 → 仍为 neutral
    assert st._keyword_sentiment("业绩与减持并存") == ("neutral", 50)


def test_keyword_sentiment_clamps_bounds():
    text = " ".join(st._BULLISH_KEYWORDS)
    sent, score = st._keyword_sentiment(text)
    assert sent == "bullish" and score == 95
    text = " ".join(st._BEARISH_KEYWORDS)
    sent, score = st._keyword_sentiment(text)
    assert sent == "bearish" and score == 5


# ── 各源解析（fake urlopen） ──
RSS_BODY = """<rss><channel>
<title>Google News</title>
<item><title>贵州茅台 发布年度业绩预增公告 - 证券时报</title></item>
<item><title>Short - X</title></item>
<item><title>Google News - daily digest something</title></item>
<item><title>NVIDIA beats earnings expectations - Reuters &amp; Co</title></item>
</channel></rss>"""


def test_fetch_googlenews(monkeypatch):
    urls = []
    _patch_urlopen(monkeypatch, RSS_BODY, urls)
    items = st._fetch_googlenews("600519", name="贵州茅台", limit=10)
    assert len(items) == 2
    assert items[0] == ("贵州茅台 发布年度业绩预增公告 - 证券时报", "googlenews")
    assert items[1][0] == "NVIDIA beats earnings expectations - Reuters & Co"
    assert "zh-CN" in urls[0] and "CN:zh-Hans" in urls[0]

    _patch_urlopen(monkeypatch, RSS_BODY, urls)
    st._fetch_googlenews("NVDA", limit=10)
    assert "en-US" in urls[-1]


def test_fetch_googlenews_error_returns_empty(monkeypatch):
    def boom(req, timeout=8):
        raise OSError("down")
    monkeypatch.setattr(st.urllib.request, "urlopen", boom)
    assert st._fetch_googlenews("600519") == []


def test_fetch_yahoo_rss(monkeypatch):
    body = """<rss><channel><title>Yahoo Finance</title>
<item><title>NVDA hits record high on AI demand</title></item>
<item><title>Yahoo Finance Video</title></item>
<item><title>Short</title></item>
</channel></rss>"""
    urls = []
    _patch_urlopen(monkeypatch, body, urls)
    items = st._fetch_yahoo_rss("NVDA", limit=10)
    assert items == [("NVDA hits record high on AI demand", "yahoo")]
    assert "s=NVDA" in urls[0]


def test_fetch_yahoo_rss_error(monkeypatch):
    monkeypatch.setattr(st.urllib.request, "urlopen",
                        lambda req, timeout=8: (_ for _ in ()).throw(OSError()))
    assert st._fetch_yahoo_rss("NVDA") == []


def test_fetch_finviz(monkeypatch):
    assert st._fetch_finviz("600519") == []  # 非纯字母 → 直接跳过
    body = """<table><tr class="cursor-pointer z-20">
<td class="fullview-news-outer"><a href="https://x">NVIDIA launches new GPU chip for AI factories</a></td>
</tr><tr class="cursor-pointer z-20">
<td><span>Short</span></td>
</tr></table>"""
    _patch_urlopen(monkeypatch, body)
    items = st._fetch_finviz("NVDA", limit=12)
    assert items == [("NVIDIA launches new GPU chip for AI factories", "finviz")]
    monkeypatch.setattr(st.urllib.request, "urlopen",
                        lambda req, timeout=8: (_ for _ in ()).throw(OSError()))
    assert st._fetch_finviz("NVDA") == []


def test_fetch_stocktwits(monkeypatch):
    assert st._fetch_stocktwits("0700.HK") == []
    body = json.dumps({"messages": [
        {"body": "$NVDA looks strong into earnings, buying calls"},
        {"body": "short"},
        {"body": "   "},
    ]})
    _patch_urlopen(monkeypatch, body)
    items = st._fetch_stocktwits("NVDA", limit=5)
    assert len(items) == 1
    assert items[0][1] == "stocktwits"
    assert "$NVDA" not in items[0][0]
    assert items[0][0].startswith("looks strong")
    monkeypatch.setattr(st.urllib.request, "urlopen",
                        lambda req, timeout=8: (_ for _ in ()).throw(OSError()))
    assert st._fetch_stocktwits("NVDA") == []


def test_fetch_eastmoney_announcements(monkeypatch):
    body = json.dumps({"data": {"list": [
        {"title": "关于回购股份的公告 (600519:SH)"},
        {"title": "abc"},
        {"title": "2025年年度报告摘要"},
    ]}})
    _patch_urlopen(monkeypatch, body)
    items = st._fetch_eastmoney_announcements("600519", limit=8)
    titles = [t for t, _ in items]
    assert "关于回购股份的公告" in titles
    assert "2025年年度报告摘要" in titles
    assert all(s == "eastmoney" for _, s in items)
    assert not any("(600519:SH)" in t for t in titles)

    monkeypatch.setattr(st.urllib.request, "urlopen",
                        lambda req, timeout=8: (_ for _ in ()).throw(OSError()))
    assert st._fetch_eastmoney_announcements("600519") == []


def test_fetch_quote_context(offline):
    items = st._fetch_quote_context("600519")
    assert len(items) == 1
    title, src = items[0]
    assert src == "sina"
    assert "最新价" in title and "600519" in title

    # 行情异常 → 空
    import alphalith.data as data_mod

    def boom(sym):
        raise RuntimeError("down")
    orig = data_mod.load_market_data
    data_mod.load_market_data = boom
    try:
        assert st._fetch_quote_context("600519") == []
    finally:
        data_mod.load_market_data = orig


# ── 自定义数据源 ──
def test_fetch_custom_source_rss(monkeypatch):
    body = """<rss><channel>
<item><title>Custom feed headline about the company</title></item>
<item><title>tiny</title></item>
</channel></rss>"""
    urls = []
    _patch_urlopen(monkeypatch, body, urls)
    cfg = {"url": "https://example.com/feed?q={symbol}&n={name}", "type": "rss"}
    items = st._fetch_custom_source("mysrc", cfg, "600519", name="贵州茅台")
    assert items == [("Custom feed headline about the company", "mysrc")]
    assert "q=600519" in urls[0]
    assert "%E8%B4%B5" in urls[0]  # name 被 urlencode


def test_fetch_custom_source_json_api(monkeypatch):
    body = json.dumps({"data": {"items": [
        {"headline": "Custom JSON headline one"},
        {"headline": "Custom JSON headline two"},
        {"headline": ""},
    ]}})
    _patch_urlopen(monkeypatch, body)
    cfg = {"url": "https://api.example.com/{symbol}", "type": "json_api",
           "item_path": "data.items", "field": "headline"}
    items = st._fetch_custom_source("myjson", cfg, "NVDA")
    assert [t for t, _ in items] == ["Custom JSON headline one", "Custom JSON headline two"]

    # 嵌套 list 索引 + 缺字段回退
    body2 = json.dumps({"a": [{"b": [{"title": "Indexed headline works"}]}]})
    _patch_urlopen(monkeypatch, body2)
    cfg2 = {"url": "https://api.example.com/{symbol}", "type": "json_api",
            "item_path": "a.0.b", "field": "title"}
    assert st._fetch_custom_source("s", cfg2, "X") == [("Indexed headline works", "s")]


def test_fetch_custom_source_html_scrape_and_errors(monkeypatch):
    body = "<html><li>Breaking news about the company today</li><li>short</li></html>"
    _patch_urlopen(monkeypatch, body)
    cfg = {"url": "https://example.com/{symbol}", "type": "html_scrape",
           "item_path": r"<li>(.*?)</li>"}
    items = st._fetch_custom_source("myhtml", cfg, "NVDA")
    assert [t for t, _ in items] == ["Breaking news about the company today"]

    # 无 url → []
    assert st._fetch_custom_source("x", {"type": "rss"}, "NVDA") == []

    # 网络异常 → []
    monkeypatch.setattr(st.urllib.request, "urlopen",
                        lambda req, timeout=10: (_ for _ in ()).throw(OSError()))
    assert st._fetch_custom_source("x", {"url": "https://x/{symbol}"}, "NVDA") == []


def test_load_custom_sources_reads_config(tmp_path, monkeypatch):
    from alphalith import gui
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({
        "custom_sentiment_sources": {
            "myfeed": {"name": "My Feed", "url": "https://x/{symbol}", "type": "rss"},
        }
    }), encoding="utf-8")
    monkeypatch.setattr(gui, "CONFIG_PATH", cfg_path)
    loaded = st._load_custom_sources()
    assert "myfeed" in loaded
    assert loaded["myfeed"]["url"] == "https://x/{symbol}"


def test_load_custom_sources_no_config(tmp_path, monkeypatch):
    from alphalith import gui
    monkeypatch.setattr(gui, "CONFIG_PATH", tmp_path / "none.json")
    assert st._load_custom_sources() == {}


# ── fetch_all_sources / fetch_news ──
def test_fetch_all_sources_dedupes_and_counts(monkeypatch):
    calls = []

    def fake_gl(symbol, name="", limit=10):
        calls.append(("gl", symbol, name))
        return [("Headline one about stock - A", "googlenews"),
                ("Headline two about stock - B", "googlenews")]

    def fake_yahoo(symbol, limit=10):
        calls.append(("yahoo", symbol))
        return [("Headline one about stock - A", "yahoo"),  # 前 40 字符重复
                ("Yahoo unique headline - C", "yahoo")]

    monkeypatch.setattr(st, "_load_custom_sources", lambda: {})
    monkeypatch.setattr(st, "_SOURCE_FETCHERS", {
        "googlenews": fake_gl, "yahoo": fake_yahoo,
    })
    items, stats = st.fetch_all_sources("600519", name="贵州茅台",
                                        enabled_sources=["googlenews", "yahoo", "unknown"], limit=20)
    # 去重按前 40 字符：Headline one 只保留 google 那条
    assert ("Headline one about stock - A", "googlenews") in items
    assert ("Headline two about stock - B", "googlenews") in items
    assert ("Yahoo unique headline - C", "yahoo") in items
    assert len(items) == 3
    assert stats == {"googlenews": 2, "yahoo": 2}
    assert ("gl", "600519", "贵州茅台") in calls
    assert ("yahoo", "600519") in calls

    # limit 截断
    items2, _ = st.fetch_all_sources("600519", enabled_sources=["googlenews", "yahoo"], limit=1)
    assert len(items2) == 1


def test_fetch_all_sources_handles_fetcher_exception(monkeypatch):
    def boom(symbol, limit=10):
        raise RuntimeError("down")

    monkeypatch.setattr(st, "_load_custom_sources", lambda: {})
    monkeypatch.setattr(st, "_SOURCE_FETCHERS", {"yahoo": boom})
    items, stats = st.fetch_all_sources("NVDA", enabled_sources=["yahoo"])
    assert items == [] and stats == {}


def test_fetch_all_sources_uses_custom_source(monkeypatch):
    body = "<rss><item><title>My custom rss headline long enough</title></item></rss>"
    _patch_urlopen(monkeypatch, body)
    monkeypatch.setattr(st, "_SOURCE_FETCHERS", {})
    monkeypatch.setattr(st, "_load_custom_sources", lambda: {
        "myrss": {"url": "https://example.com/{symbol}", "type": "rss"},
    })
    items, stats = st.fetch_all_sources("NVDA", enabled_sources=["myrss"])
    assert items == [("My custom rss headline long enough", "myrss")]
    assert stats == {"myrss": 1}


def test_fetch_news_returns_titles(monkeypatch):
    monkeypatch.setattr(st, "fetch_all_sources",
                        lambda symbol, limit=12: ([("A", "x"), ("B", "x")], {"x": 2}))
    assert st.fetch_news("NVDA") == ["A", "B"]


# ── analyze() ──
def test_analyze_no_data(monkeypatch):
    monkeypatch.setattr("alphalith.data.load_market_data",
                        lambda sym: (_ for _ in ()).throw(RuntimeError("offline")))
    monkeypatch.setattr(st, "fetch_all_sources", lambda *a, **k: ([], {}))
    r = st.analyze("600519")
    assert r.symbol == "600519"
    assert r.overall_sentiment == "neutral"
    assert r.overall_score == 50
    assert r.data_source == "none"
    assert "未找到" in r.summary


def test_analyze_with_llm(monkeypatch):
    monkeypatch.setattr("alphalith.data.load_market_data",
                        lambda sym: SimpleNamespace(quote=SimpleNamespace(name="贵州茅台")))
    monkeypatch.setattr(st, "fetch_all_sources", lambda *a, **k: (
        [("[googlenews] 贵州茅台 业绩预增 - 证券时报", "googlenews"),
         ("[eastmoney] 贵州茅台 回购公告", "eastmoney")],
        {"googlenews": 1, "eastmoney": 1},
    ))
    llm_reply = json.dumps({
        "overall_sentiment": "bullish",
        "overall_score": 78,
        "confidence": 0.82,
        "summary": "业绩预增叠加回购，情绪偏多。",
        "items": [
            {"title": "[googlenews] 贵州茅台 业绩预增", "sentiment": "bullish", "score": 80},
            {"title": "无来源前缀的标题", "sentiment": "neutral", "score": 50},
        ],
    }, ensure_ascii=False)
    seen = {}

    class FakeLLM:
        def chat(self, prompt, system=""):
            seen["prompt"] = prompt
            seen["system"] = system
            return f"```json\n{llm_reply}\n```"

    monkeypatch.setattr("alphalith.llm.get_llm", lambda: FakeLLM())
    r = st.analyze("600519")
    assert r.name == "贵州茅台"
    assert r.overall_sentiment == "bullish"
    assert r.overall_score == 78
    assert r.confidence == 0.82
    assert r.summary.startswith("业绩预增")
    assert "LLM分析" in r.data_source
    assert "贵州茅台" in seen["prompt"]
    # [src] 前缀被拆出为 source
    assert r.headlines[0].source == "googlenews"
    assert r.headlines[0].title == "贵州茅台 业绩预增"
    assert r.headlines[0].sentiment == "bullish" and r.headlines[0].score == 80.0
    assert r.headlines[1].source == "unknown"
    assert r.source_stats == {"googlenews": 1, "eastmoney": 1}


def test_analyze_falls_back_to_keywords(monkeypatch):
    monkeypatch.setattr("alphalith.data.load_market_data",
                        lambda sym: SimpleNamespace(quote=SimpleNamespace(name="NVDA")))
    monkeypatch.setattr(st, "fetch_all_sources", lambda *a, **k: (
        [("NVDA 业绩大涨 创新高 利好", "googlenews"),
         ("NVDA 业绩暴雷 下跌 亏损", "eastmoney"),
         ("NVDA 召开年度股东大会", "yahoo")],
        {"googlenews": 1, "eastmoney": 1, "yahoo": 1},
    ))

    class BadLLM:
        def chat(self, prompt, system=""):
            raise RuntimeError("llm down")

    monkeypatch.setattr("alphalith.llm.get_llm", lambda: BadLLM())
    r = st.analyze("NVDA")
    assert r.confidence == 0.3
    assert "关键词情绪分析" in r.summary
    assert "关键词分析" in r.data_source
    assert r.overall_sentiment == "neutral"  # 1 多 1 空 → 50
    assert r.overall_score == 50.0
    assert len(r.headlines) == 3
    assert r.headlines[0].sentiment == "bullish"
    assert r.headlines[1].sentiment == "bearish"
    assert r.headlines[2].sentiment == "neutral"
    assert all(h.source for h in r.headlines)


def test_analyze_fallback_all_bullish(monkeypatch):
    monkeypatch.setattr("alphalith.data.load_market_data",
                        lambda sym: SimpleNamespace(quote=SimpleNamespace(name="NVDA")))
    monkeypatch.setattr(st, "fetch_all_sources", lambda *a, **k: (
        [("NVDA 大涨 利好 回购", "googlenews"), ("NVDA 增长 超预期", "yahoo")],
        {"googlenews": 1, "yahoo": 1},
    ))
    monkeypatch.setattr("alphalith.llm.get_llm",
                        lambda: (_ for _ in ()).throw(RuntimeError("no llm")))
    r = st.analyze("NVDA")
    assert r.overall_sentiment == "bullish"
    assert r.overall_score == 90.0  # 50 + (2-0)/2*40


def test_analyze_fallback_all_bearish(monkeypatch):
    monkeypatch.setattr("alphalith.data.load_market_data",
                        lambda sym: SimpleNamespace(quote=SimpleNamespace(name="NVDA")))
    monkeypatch.setattr(st, "fetch_all_sources", lambda *a, **k: (
        [("NVDA 暴雷 下跌 亏损", "googlenews"), ("NVDA 不及预期 利空", "yahoo")],
        {"googlenews": 1, "yahoo": 1},
    ))
    monkeypatch.setattr("alphalith.llm.get_llm",
                        lambda: (_ for _ in ()).throw(RuntimeError("no llm")))
    r = st.analyze("NVDA")
    assert r.overall_sentiment == "bearish"
    assert r.overall_score == 10.0
