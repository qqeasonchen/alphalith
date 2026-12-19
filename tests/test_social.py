"""xueqiu.py / reddit.py 社交情绪测试（符号映射回归 + 情绪打分）。"""
from __future__ import annotations

import json

import pytest

from alphalith import reddit, xueqiu


class FakeResp:
    def __init__(self, body):
        self._body = body.encode("utf-8") if isinstance(body, str) else body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._body


def _patch_urlopen(monkeypatch, payload, captured=None):
    def fake(req, timeout=15):
        if captured is not None:
            captured.append(req.full_url)
        body = payload if isinstance(payload, (bytes, str)) else json.dumps(payload)
        return FakeResp(body)
    monkeypatch.setattr("urllib.request.urlopen", fake)


# ══════════════ 雪球 ══════════════
@pytest.mark.parametrize("symbol,expected", [
    ("600519", "SH600519"),
    ("600519.SS", "SH600519"),
    ("900901", "SH900901"),
    ("000001", "SZ000001"),
    ("000001.SZ", "SZ000001"),
    ("300750", "SZ300750"),
    ("0700.HK", "00700"),
    ("9988.HK", "09988"),
    ("AAPL", "AAPL"),
    ("NASDAQ:NVDA", "NVDA"),
])
def test_xueqiu_symbol_mapping(monkeypatch, symbol, expected):
    urls = []
    _patch_urlopen(monkeypatch, {"list": []}, urls)
    assert xueqiu._fetch_xueqiu_status(symbol) == []
    assert f"symbol={expected}&" in urls[0]


def test_xueqiu_status_parses_posts(monkeypatch):
    payload = {"list": [
        {"text": "<b>贵州茅台</b> 业绩不错 &amp; 分红", "reply_count": 3,
         "retweet_count": 1, "like_count": 10, "created_at": 123},
        {"title": "只有标题的帖子", "reply_count": 0, "retweet_count": 0,
         "like_count": 2, "created_at": 124},
        {"text": "x" * 300, "like_count": 1},
    ]}
    _patch_urlopen(monkeypatch, payload)
    posts = xueqiu._fetch_xueqiu_status("600519", count=10)
    assert len(posts) == 3
    assert posts[0]["text"].startswith("贵州茅台 业绩不错")
    assert "<b>" not in posts[0]["text"]
    assert posts[0]["reply_count"] == 3 and posts[0]["like_count"] == 10
    assert posts[1]["text"] == "只有标题的帖子"
    assert len(posts[2]["text"]) == 200  # 截断 200


def test_xueqiu_status_count_limit_and_error(monkeypatch):
    payload = {"list": [{"text": f"post {i}"} for i in range(10)]}
    _patch_urlopen(monkeypatch, payload)
    assert len(xueqiu._fetch_xueqiu_status("600519", count=3)) == 3

    monkeypatch.setattr("urllib.request.urlopen",
                        lambda req, timeout=15: (_ for _ in ()).throw(OSError()))
    assert xueqiu._fetch_xueqiu_status("600519") == []

    # 非法 JSON
    _patch_urlopen(monkeypatch, "not json")
    assert xueqiu._fetch_xueqiu_status("600519") == []


def test_xueqiu_hot(monkeypatch):
    payload = {"list": [{"text": f"<p>hot {i}</p>", "like_count": i} for i in range(20)]}
    _patch_urlopen(monkeypatch, payload)
    posts = xueqiu._fetch_xueqiu_hot()
    assert len(posts) == 15
    assert posts[0]["text"] == "hot 0"
    assert posts[0]["like_count"] == 0

    monkeypatch.setattr("urllib.request.urlopen",
                        lambda req, timeout=15: (_ for _ in ()).throw(OSError()))
    assert xueqiu._fetch_xueqiu_hot() == []


def test_search_sentiment_no_posts(monkeypatch):
    monkeypatch.setattr(xueqiu, "_fetch_xueqiu_status", lambda *a, **k: [])
    assert xueqiu.search_sentiment("600519") == {
        "score": 0.5, "label": "neutral", "total": 0, "sentiment": "无雪球数据",
    }


def test_search_sentiment_fallback_to_name(monkeypatch):
    calls = []

    def fake(symbol, count=10):
        calls.append(symbol)
        if symbol == "贵州茅台":
            return [{"text": "茅台 看多 买入", "like_count": 5}]
        return []

    monkeypatch.setattr(xueqiu, "_fetch_xueqiu_status", fake)
    r = xueqiu.search_sentiment("600519", name="贵州茅台")
    assert calls == ["600519", "贵州茅台"]
    assert r["label"] == "bullish"
    assert r["total"] == 1 and r["total_likes"] == 5


def test_search_sentiment_bullish_bearish_neutral(monkeypatch):
    posts_bull = [
        {"text": "看多 买入 加仓", "like_count": 7},
        {"text": "利好 突破 主升浪", "like_count": 3},
    ]
    monkeypatch.setattr(xueqiu, "_fetch_xueqiu_status", lambda s, count=10: posts_bull)
    r = xueqiu.search_sentiment("600519")
    assert r["label"] == "bullish"
    assert r["score"] == pytest.approx(0.85)
    assert r["bull_count"] == 2 and r["bear_count"] == 0 and r["total"] == 2
    assert "雪球看多" in r["sentiment"] and "10赞" in r["sentiment"]

    posts_bear = [
        {"text": "看空 卖出 止损", "like_count": 1},
        {"text": "利空 下跌 套牢", "like_count": 2},
    ]
    monkeypatch.setattr(xueqiu, "_fetch_xueqiu_status", lambda s, count=10: posts_bear)
    r = xueqiu.search_sentiment("600519")
    assert r["label"] == "bearish"
    assert r["score"] == pytest.approx(0.15)
    assert "雪球看空" in r["sentiment"]

    posts_mixed = [
        {"text": "看多 买入", "like_count": 1},
        {"text": "看空 卖出", "like_count": 1},
        {"text": "看看公告再说", "like_count": 1},
    ]
    monkeypatch.setattr(xueqiu, "_fetch_xueqiu_status", lambda s, count=10: posts_mixed)
    r = xueqiu.search_sentiment("600519")
    assert r["label"] == "neutral"
    assert r["score"] == pytest.approx(0.5)
    assert r["total"] == 3
    assert "雪球中性" in r["sentiment"]


def test_top_headlines(monkeypatch):
    monkeypatch.setattr(xueqiu, "_fetch_xueqiu_status", lambda s, count=5: [
        {"text": "A" * 100}, {"text": ""}, {"text": "短标题"},
    ])
    heads = xueqiu.top_headlines("600519", limit=2)
    assert len(heads) == 2
    assert heads[0] == "[雪球] " + "A" * 80
    assert heads[1] == "[雪球] 短标题"


# ══════════════ Reddit ══════════════
def test_reddit_fetch_subreddit(monkeypatch):
    payload = {"data": {"children": [
        {"data": {"title": "NVDA DD", "selftext": "x" * 500, "score": 99,
                  "num_comments": 12, "upvote_ratio": 0.9, "subreddit": "stocks",
                  "created_utc": 111, "permalink": "/r/stocks/1"}},
    ]}}
    urls = []
    _patch_urlopen(monkeypatch, payload, urls)
    posts = reddit._fetch_subreddit("stocks", "NVDA", limit=10)
    assert len(posts) == 1
    p = posts[0]
    assert p["title"] == "NVDA DD"
    assert len(p["selftext"]) == 300
    assert p["score"] == 99 and p["num_comments"] == 12
    assert p["subreddit"] == "stocks" and p["permalink"] == "/r/stocks/1"
    assert "stocks/search.json" in urls[0] and "q=NVDA" in urls[0]


def test_reddit_fetch_subreddit_error(monkeypatch):
    monkeypatch.setattr("urllib.request.urlopen",
                        lambda req, timeout=15: (_ for _ in ()).throw(OSError()))
    assert reddit._fetch_subreddit("stocks", "NVDA") == []


def test_reddit_fetch_hot_skips_stickied(monkeypatch):
    payload = {"data": {"children": [
        {"data": {"title": "Pinned mod post", "stickied": True}},
        {"data": {"title": "NVDA to the moon", "score": 500}},
    ]}}
    _patch_urlopen(monkeypatch, payload)
    posts = reddit._fetch_hot("wallstreetbets")
    assert len(posts) == 1
    assert posts[0]["title"] == "NVDA to the moon"
    assert posts[0]["selftext"] == ""

    monkeypatch.setattr("urllib.request.urlopen",
                        lambda req, timeout=15: (_ for _ in ()).throw(OSError()))
    assert reddit._fetch_hot("wallstreetbets") == []


def test_reddit_search_ticker_search_only(monkeypatch):
    calls = []

    def fake_search(sub, query, limit=10):
        calls.append((sub, query))
        return [
            {"title": f"{sub} NVDA analysis", "score": 10, "num_comments": 1,
             "upvote_ratio": 0.8, "selftext": "", "subreddit": sub},
            {"title": "DUPLICATE TITLE that is long enough to match", "score": 5,
             "num_comments": 0, "upvote_ratio": 0.5, "selftext": "", "subreddit": sub},
            {"title": "duplicate title that is long enough to match 2", "score": 7,
             "num_comments": 0, "upvote_ratio": 0.5, "selftext": "", "subreddit": sub},
        ]

    monkeypatch.setattr(reddit, "_fetch_subreddit", fake_search)
    monkeypatch.setattr(reddit, "_fetch_hot",
                        lambda sub, limit=15: pytest.fail("不该走到热门补位"))
    # limit=3 → 第一轮已有 3 条，但 < limit*2=6 会继续第二个 sub，直到 >=6
    posts = reddit.search_ticker("NVDA", limit=3)
    assert len(calls) == 2
    # 前 40 字符相同的两条重复只保留分数更高的（7）
    dupes = [p for p in posts if p["title"].lower().startswith("duplicate title")]
    assert len(dupes) == 1 and dupes[0]["score"] == 7
    assert posts == sorted(posts, key=lambda p: p["score"], reverse=True)


def test_reddit_search_ticker_hot_fallback_filters(monkeypatch):
    # 搜索只返回 1 条（< limit）→ 触发热门补位
    monkeypatch.setattr(reddit, "_fetch_subreddit", lambda sub, query, limit=10: [
        {"title": "NVDA something", "score": 100, "num_comments": 1,
         "upvote_ratio": 0.9, "selftext": "", "subreddit": sub},
    ])
    hot_posts = [
        {"title": "MSFT unrelated news", "score": 10, "num_comments": 0,
         "upvote_ratio": 0.5, "selftext": "", "subreddit": "wsb"},
        {"title": "NVDA hot thread", "score": 50, "num_comments": 0,
         "upvote_ratio": 0.5, "selftext": "", "subreddit": "wsb"},
        {"title": "YOLO on something", "score": 30, "num_comments": 0,
         "upvote_ratio": 0.5, "selftext": "", "subreddit": "wsb"},
        {"title": "Boring insurance talk", "score": 5, "num_comments": 0,
         "upvote_ratio": 0.5, "selftext": "", "subreddit": "wsb"},
    ]
    hot_calls = []

    def fake_hot(sub, limit=15):
        hot_calls.append(sub)
        return hot_posts

    monkeypatch.setattr(reddit, "_fetch_hot", fake_hot)
    posts = reddit.search_ticker("NVDA", limit=5)
    titles = [p["title"] for p in posts]
    assert "NVDA hot thread" in titles
    assert "YOLO on something" in titles
    assert "MSFT unrelated news" not in titles
    assert "Boring insurance talk" not in titles
    assert hot_calls  # 确实走了热门补位
    # 按 score 降序
    assert titles[0] == "NVDA something"


def test_reddit_sentiment_score():
    assert reddit.sentiment_score([]) == {
        "score": 0.5, "label": "neutral", "total": 0, "sentiment": "无 Reddit 数据",
    }

    bull = [
        {"title": "NVDA to the moon rocket", "score": 100, "num_comments": 5, "upvote_ratio": 0.9},
        {"title": "Strong buy bullish breakout", "score": 50, "num_comments": 2, "upvote_ratio": 0.9},
    ]
    r = reddit.sentiment_score(bull)
    assert r["label"] == "bullish"
    assert r["score"] == pytest.approx(0.5 + 0.3 + 0.08)
    assert r["bull_count"] == 2 and r["bear_count"] == 0
    assert r["total"] == 2
    assert r["total_score"] == 150 and r["total_comments"] == 7
    assert r["avg_upvote"] == pytest.approx(0.9)
    assert "Reddit 看多" in r["sentiment"]

    bear = [
        {"title": "Crash dump bearish sell", "score": 10, "num_comments": 1, "upvote_ratio": 0.1},
        {"title": "Put position after downgrade", "score": 5, "num_comments": 0, "upvote_ratio": 0.1},
    ]
    r = reddit.sentiment_score(bear)
    assert r["label"] == "bearish"
    assert r["score"] == pytest.approx(0.5 - 0.3 - 0.08)
    assert "Reddit 看空" in r["sentiment"]

    neutral = [
        {"title": "Company holds annual meeting", "score": 1, "num_comments": 0, "upvote_ratio": 0.5},
    ]
    r = reddit.sentiment_score(neutral)
    assert r["label"] == "neutral"
    assert r["score"] == pytest.approx(0.5)
    assert "Reddit 中性" in r["sentiment"]

    # 分数被夹在 [0, 1]
    assert 0.0 <= reddit.sentiment_score(bull)["score"] <= 1.0
