"""GUI 测试：认证工具、配置合并、HTTP API 路由（离线）。"""
from __future__ import annotations

import json
import os
import threading
import urllib.error
import urllib.request
from http.server import HTTPServer
from types import SimpleNamespace

import pytest

from alphalith import gui


# ══════════════════ 纯工具函数 ══════════════════
@pytest.fixture
def gui_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(gui, "CONFIG_PATH", tmp_path / "config.json")
    monkeypatch.setattr(gui, "USERS_PATH", tmp_path / "users.json")
    gui._SESSIONS.clear()
    yield tmp_path
    gui._SESSIONS.clear()


def test_password_hash_and_verify():
    h, salt = gui._hash_password("secret123")
    assert len(salt) == 32 and len(h) == 64
    assert gui._verify_password("secret123", h, salt) is True
    assert gui._verify_password("wrong", h, salt) is False
    # 相同盐 → 相同结果
    h2, _ = gui._hash_password("secret123", salt)
    assert h2 == h
    # 随机盐
    h3, salt3 = gui._hash_password("secret123")
    assert salt3 != salt and h3 != h


@pytest.mark.parametrize("name,ok", [
    ("ab", True), ("a", False), ("" , False), ("x" * 33, False),
    ("user_01", True), ("中文用户", True), ("bad name", False), ("bad/name", False),
])
def test_validate_username(name, ok):
    err = gui._validate_username(name)
    assert (err is None) is ok


def test_validate_password():
    assert gui._validate_password("123456") is None
    assert "不能为空" in gui._validate_password("")
    assert "6-128" in gui._validate_password("12345")
    assert "6-128" in gui._validate_password("x" * 129)


def test_sessions_lifecycle(gui_paths):
    token = gui._create_session("alice")
    sess = gui._get_session(token)
    assert sess["username"] == "alice"
    assert sess["expires"] > sess["created"]

    assert gui._get_session("") is None
    assert gui._get_session("nope") is None

    # 过期
    sess["expires"] = 0
    assert gui._get_session(token) is None
    assert token not in gui._SESSIONS

    token2 = gui._create_session("bob")
    gui._delete_session(token2)
    assert gui._get_session(token2) is None
    gui._delete_session("")  # 不报错


def test_default_admin_creation(gui_paths):
    users = gui._ensure_default_admin()
    assert gui.DEFAULT_ADMIN_USERNAME in users
    admin = users[gui.DEFAULT_ADMIN_USERNAME]
    assert admin["role"] == "admin" and admin["is_default"] is True
    assert gui._verify_password(gui.DEFAULT_ADMIN_PASSWORD,
                                admin["password_hash"], admin["salt"])
    # 已存在则不再重建
    users2 = gui._ensure_default_admin()
    assert users2 == users
    # 文件权限 0600
    assert oct(os.stat(gui.USERS_PATH).st_mode & 0o777) == "0o600"

    # 损坏的用户文件 → 视为空
    gui.USERS_PATH.write_text("{broken")
    assert gui._load_users() == {}


def test_config_load_save_and_deep_merge(gui_paths):
    cfg = gui.load_config()
    assert cfg["provider"] == "deepseek"
    assert "deepseek" in cfg["providers"]

    # 返回值不能污染 DEFAULT_CONFIG（深拷贝回归）
    cfg["custom_sentiment_sources"]["leak"] = {"name": "x"}
    cfg["providers"]["deepseek"]["models"].clear()
    fresh = gui.load_config()
    assert fresh["custom_sentiment_sources"] == {}
    assert fresh["providers"]["deepseek"]["models"]

    # 局部配置 → 深度合并
    gui.CONFIG_PATH.write_text(json.dumps({
        "provider": "openai",
        "advanced": {"retry": 9},
        "custom_sentiment_sources": {"myfeed": {"name": "My"}},
    }), encoding="utf-8")
    merged = gui.load_config()
    assert merged["provider"] == "openai"
    assert merged["advanced"]["retry"] == 9
    assert merged["advanced"]["max_agents"] == 5  # 未覆盖的默认值保留
    assert "deepseek" in merged["providers"]
    assert merged["custom_sentiment_sources"]["myfeed"]["name"] == "My"

    # 损坏 JSON → 默认配置
    gui.CONFIG_PATH.write_text("{bad json")
    assert gui.load_config()["provider"] == "deepseek"

    # save_config 后能读回
    gui.save_config({"provider": "kimi", "nested": {"a": 1}})
    back = gui.load_config()
    assert back["provider"] == "kimi" and back["nested"] == {"a": 1}


def test_deep_merge_pure():
    base = {"a": 1, "b": {"c": 2, "d": 3}}
    out = gui._deep_merge(base, {"b": {"c": 9}, "e": 5})
    assert out == {"a": 1, "b": {"c": 9, "d": 3}, "e": 5}


# ══════════════════ HTTP 集成 ══════════════════
class Client:
    def __init__(self, base: str):
        self.base = base
        self.cookie = ""

    def request(self, method: str, path: str, body=None, headers=None):
        data = json.dumps(body).encode("utf-8") if body is not None else None
        h = {}
        if body is not None:
            h["Content-Type"] = "application/json"
        if self.cookie:
            h["Cookie"] = f"alphalith_session={self.cookie}"
        h.update(headers or {})
        req = urllib.request.Request(self.base + path, data=data, headers=h, method=method)
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                raw = r.read()
                status = r.status
                resp_headers = dict(r.headers)
        except urllib.error.HTTPError as e:
            raw = e.read()
            status = e.code
            resp_headers = dict(e.headers)
        ctype = resp_headers.get("Content-Type", "")
        payload = json.loads(raw.decode("utf-8")) if "json" in ctype and raw else raw.decode("utf-8", "replace")
        set_cookie = resp_headers.get("Set-Cookie", "")
        if set_cookie.startswith("alphalith_session="):
            val = set_cookie.split(";", 1)[0].split("=", 1)[1]
            self.cookie = val
        return status, payload, resp_headers


@pytest.fixture
def server(gui_paths, monkeypatch):
    gui._ensure_default_admin()
    httpd = HTTPServer(("127.0.0.1", 0), gui.GuiHandler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    host, port = httpd.server_address[:2]
    try:
        yield Client(f"http://{host}:{port}")
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_static_and_public_endpoints(server):
    status, html, _ = server.request("GET", "/")
    assert status == 200
    assert "<html" in html.lower() and "Alphalith" in html

    status, cfg, _ = server.request("GET", "/api/config")
    assert status == 200
    assert cfg["_version"] == gui.__version__
    assert "providers" in cfg

    status, me, _ = server.request("GET", "/api/auth/me")
    assert status == 200 and me["logged_in"] is False
    assert me["user_count"] == 1 and me["has_default_admin"] is True

    status, agents, _ = server.request("GET", "/api/agents/status")
    assert status == 200 and isinstance(agents["agents"], list)

    status, body, _ = server.request("GET", "/api/nope")
    assert status == 404 and body["error"] == "Not found"
    status, body, _ = server.request("POST", "/api/nope", {})
    assert status == 404
    status, _html, _ = server.request("OPTIONS", "/api/config")
    assert status == 204


def test_register_login_logout_flow(server):
    # 用户名过短 → 400
    status, body, _ = server.request("POST", "/api/auth/register",
                                     {"username": "a", "password": "123456"})
    assert status == 400 and "用户名" in body["error"]
    # 密码过短 → 400
    status, body, _ = server.request("POST", "/api/auth/register",
                                     {"username": "alice", "password": "123"})
    assert status == 400 and "密码" in body["error"]

    status, body, _ = server.request("POST", "/api/auth/register",
                                     {"username": "alice", "password": "secret1",
                                      "display_name": "爱丽丝"})
    assert status == 200 and body["ok"] is True and body["display_name"] == "爱丽丝"
    assert server.cookie  # 自动登录下发 cookie

    status, me, _ = server.request("GET", "/api/auth/me")
    assert me["logged_in"] is True and me["username"] == "alice"
    assert me["display_name"] == "爱丽丝"

    # 重复注册 → 409
    status, body, _ = server.request("POST", "/api/auth/register",
                                     {"username": "alice", "password": "secret1"})
    assert status == 409

    # 登出
    status, body, _ = server.request("GET", "/api/auth/logout")
    assert status == 200 and body["ok"] is True
    server.cookie = ""
    status, me, _ = server.request("GET", "/api/auth/me")
    assert me["logged_in"] is False and me["user_count"] == 2

    # 登录：不存在 / 密码错误 → 401
    status, _, _ = server.request("POST", "/api/auth/login",
                                  {"username": "nobody", "password": "secret1"})
    assert status == 401
    status, _, _ = server.request("POST", "/api/auth/login",
                                  {"username": "alice", "password": "wrong"})
    assert status == 401
    status, _, _ = server.request("POST", "/api/auth/login",
                                  {"username": "", "password": ""})
    assert status == 400

    status, body, _ = server.request("POST", "/api/auth/login",
                                     {"username": "alice", "password": "secret1"})
    assert status == 200 and body["ok"] is True
    status, me, _ = server.request("GET", "/api/auth/me")
    assert me["logged_in"] is True and me["username"] == "alice"


def test_resolve_endpoint(server):
    status, body, _ = server.request("POST", "/api/resolve", {"text": "帮我分析贵州茅台"})
    assert status == 200
    assert body["symbol"] == "600519.SS"

    status, body, _ = server.request("POST", "/api/resolve", {"query": "看看 600519 走势"})
    assert body["symbol"] == "600519.SS"

    status, body, _ = server.request("POST", "/api/resolve", {"text": "0700.HK 怎么样"})
    assert body["symbol"] == "0700.HK" and body["market"] == "hk_stock"

    status, body, _ = server.request("POST", "/api/resolve", {"text": "NVDA outlook"})
    assert body["symbol"] == "NASDAQ:NVDA"

    status, body, _ = server.request("POST", "/api/resolve", {"text": "???"})
    assert status == 200 and body["symbol"] == "" and "error" in body


def test_watchlist_endpoints(server):
    status, body, _ = server.request("POST", "/api/watchlist/lists", {"action": "create", "name": "核心"})
    assert status == 200 and body["ok"] is True
    list_id = body["list"]["id"]

    status, body, _ = server.request("POST", "/api/watchlist/lists", {"action": "create", "name": ""})
    assert status == 400

    status, lists, _ = server.request("GET", "/api/watchlist/lists")
    assert [x["name"] for x in lists["lists"]] == ["核心"]

    status, body, _ = server.request("POST", "/api/watchlist/items",
                                     {"action": "add", "list_id": list_id, "symbol": "600519",
                                      "notes": "底仓"})
    assert body["ok"] is True and body["item"]["symbol"] == "600519"

    status, body, _ = server.request("POST", "/api/watchlist/items",
                                     {"action": "add", "list_id": list_id, "symbol": ""})
    assert status == 400

    status, body, _ = server.request("GET", f"/api/watchlist/items?list_id={list_id}")
    assert body["list_id"] == list_id and len(body["items"]) == 1
    assert body["items"][0]["notes"] == "底仓"

    status, body, _ = server.request("POST", "/api/watchlist/items",
                                     {"action": "remove", "list_id": list_id, "symbol": "600519"})
    assert body["ok"] is True
    status, body, _ = server.request("POST", "/api/watchlist/items",
                                     {"action": "remove"})
    assert status == 400
    status, body, _ = server.request("POST", "/api/watchlist/items",
                                     {"action": "list", "list_id": list_id})
    assert body["items"] == []

    status, body, _ = server.request("POST", "/api/watchlist/lists",
                                     {"action": "rename", "list_id": list_id, "name": "改名"})
    assert body["ok"] is True
    status, body, _ = server.request("POST", "/api/watchlist/lists",
                                     {"action": "delete", "list_id": list_id})
    assert body["ok"] is True
    assert server.request("GET", "/api/watchlist/lists")[1]["lists"] == []


def test_portfolio_endpoints(server, monkeypatch):
    monkeypatch.setattr("alphalith.data.load_market_data",
                        lambda sym: SimpleNamespace(quote=SimpleNamespace(
                            price=120.0, change_pct=2.0, name="贵州茅台", source="sina")))
    status, body, _ = server.request("POST", "/api/portfolio",
                                     {"action": "add", "symbol": "600519",
                                      "entry_price": 100, "quantity": 10})
    assert status == 200 and body["ok"] is True
    pos_id = body["position"]["id"]

    status, body, _ = server.request("POST", "/api/portfolio", {"action": "add", "symbol": ""})
    assert status == 400

    status, body, _ = server.request("GET", "/api/portfolio")
    assert len(body["positions"]) == 1

    status, body, _ = server.request("POST", "/api/portfolio", {"action": "summary"})
    assert body["count"] == 1 and body["total_pnl"] == 200.0

    status, body, _ = server.request("GET", "/api/portfolio/summary")
    assert body["total_value"] == 1200.0

    status, body, _ = server.request("POST", "/api/portfolio",
                                     {"action": "update", "id": pos_id, "notes": "改"})
    assert body["ok"] is True

    status, body, _ = server.request("POST", "/api/portfolio", {"action": "bogus"})
    assert status == 400

    status, body, _ = server.request("POST", "/api/portfolio", {"action": "remove", "id": pos_id})
    assert body["ok"] is True
    assert server.request("GET", "/api/portfolio")[1]["positions"] == []


def test_alerts_endpoints(server, monkeypatch):
    monkeypatch.setattr("alphalith.data.load_market_data",
                        lambda sym: SimpleNamespace(quote=SimpleNamespace(
                            price=150.0, change_pct=3.0, name="测试股")))
    status, body, _ = server.request("POST", "/api/alerts",
                                     {"action": "create", "symbol": "600519",
                                      "condition_type": "price_above", "threshold": 140})
    assert status == 200 and body["ok"] is True
    aid = body["alert"]["id"]

    status, body, _ = server.request("POST", "/api/alerts", {"action": "create", "symbol": ""})
    assert status == 400

    status, body, _ = server.request("POST", "/api/alerts",
                                     {"action": "create", "symbol": "600519",
                                      "condition_type": "bad", "threshold": 1})
    assert status == 500 and "无效条件类型" in body["error"]

    status, body, _ = server.request("POST", "/api/alerts", {"action": "types"})
    assert "price_above" in body["types"]

    status, body, _ = server.request("POST", "/api/alerts", {"action": "list"})
    assert len(body["alerts"]) == 1

    status, body, _ = server.request("GET", "/api/alerts?symbol=600519")
    assert len(body["alerts"]) == 1

    status, body, _ = server.request("POST", "/api/alerts", {"action": "check"})
    assert body["count"] == 1 and body["triggered"][0]["current_price"] == 150.0

    status, body, _ = server.request("POST", "/api/alerts",
                                     {"action": "toggle", "id": aid, "enabled": False})
    assert body["ok"] is True
    assert server.request("GET", "/api/alerts")[1]["alerts"][0]["enabled"] is False

    status, body, _ = server.request("POST", "/api/alerts", {"action": "delete", "id": aid})
    assert body["ok"] is True
    status, body, _ = server.request("POST", "/api/alerts", {"action": "bogus"})
    assert status == 400


def test_sentiment_endpoints(server, monkeypatch):
    status, body, _ = server.request("GET", "/api/sentiment/sources")
    assert status == 200
    assert "googlenews" in body["sources"]
    assert "googlenews" in body["enabled"] and "googlenews" in body["order"]

    # 内置源冲突 → 409
    status, body, _ = server.request("POST", "/api/sentiment/sources/custom",
                                     {"action": "add", "code": "googlenews"})
    assert status == 409
    status, body, _ = server.request("POST", "/api/sentiment/sources/custom", {"action": "add"})
    assert status == 400

    status, body, _ = server.request("POST", "/api/sentiment/sources/custom", {
        "action": "add", "code": "myfeed", "name": "My Feed",
        "url": "https://example.com/rss?q={symbol}", "type": "rss",
    })
    assert status == 200 and body["ok"] is True
    assert body["source"]["name"] == "My Feed"

    status, body, _ = server.request("GET", "/api/sentiment/sources/custom")
    assert "myfeed" in body["sources"]

    status, body, _ = server.request("POST", "/api/sentiment/sources/custom",
                                     {"action": "update", "code": "myfeed", "name": "Renamed",
                                      "headers": {"X-Test": "1"}})
    assert status == 200 and body["source"]["name"] == "Renamed"
    assert body["source"]["headers"] == {"X-Test": "1"}
    status, body, _ = server.request("POST", "/api/sentiment/sources/custom",
                                     {"action": "update", "code": "missing", "name": "x"})
    assert status == 404

    # 新增源自动进入启用列表
    from alphalith.gui import load_config
    cfg = load_config()
    assert "myfeed" in cfg["sentiment_sources"]

    status, body, _ = server.request("POST", "/api/sentiment/sources/custom",
                                     {"action": "remove", "code": "myfeed"})
    assert body["ok"] is True
    status, body, _ = server.request("POST", "/api/sentiment/sources/custom",
                                     {"action": "remove", "code": "myfeed"})
    assert status == 404
    status, body, _ = server.request("POST", "/api/sentiment/sources/custom", {"action": "x"})
    assert status == 400

    # /api/sentiment
    from alphalith.sentiment import SentimentItem, SentimentReport

    def fake_analyze(symbol, force_refresh=False, enabled_sources=None):
        return SentimentReport(
            symbol=symbol, name="贵州茅台", overall_sentiment="bullish",
            overall_score=72.0, confidence=0.7,
            headlines=[SentimentItem(title="业绩预增", sentiment="bullish", score=80, source="googlenews")],
            summary="偏多", data_source="关键字", source_stats={"googlenews": 1},
        )

    monkeypatch.setattr("alphalith.sentiment.analyze", fake_analyze)
    status, body, _ = server.request("POST", "/api/sentiment", {"symbol": "600519"})
    assert status == 200
    assert body["overall_sentiment"] == "bullish"
    assert body["headlines"][0]["source"] == "googlenews"
    assert body["source_stats"] == {"googlenews": 1}

    status, body, _ = server.request("POST", "/api/sentiment", {"symbol": ""})
    assert status == 400


def test_chat_config_and_config_test(server, monkeypatch):
    status, body, _ = server.request("POST", "/api/chat", {"message": ""})
    assert status == 400

    status, body, _ = server.request("POST", "/api/chat", {"message": "你好"})
    assert status == 200
    assert "立场" in body["reply"]
    assert body["usage"]["calls"] >= 1

    # 保存配置
    status, body, _ = server.request("POST", "/api/config", {"provider": "kimi", "api_key": "k"})
    assert status == 200 and body["ok"] is True
    _, cfg, _ = server.request("GET", "/api/config")
    assert cfg["provider"] == "kimi" and cfg["api_key"] == "k"

    # 非法 JSON
    req = urllib.request.Request(server.base + "/api/config", data=b"{bad",
                                 method="POST", headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as ei:
        urllib.request.urlopen(req, timeout=10)
    assert ei.value.code == 400

    # 测试模型连接
    status, body, _ = server.request("POST", "/api/config/test", {"base_url": ""})
    assert status == 400
    status, body, _ = server.request("POST", "/api/config/test",
                                     {"base_url": "https://api.x.com/v1", "api_key": ""})
    assert status == 200 and body["ok"] is False and "API Key" in body["error"]

    class FakeResp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self):
            return json.dumps({"model": "m-test", "choices": []}).encode()

    real_urlopen = urllib.request.urlopen

    def fake_urlopen(req, timeout=10):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "127.0.0.1" in url:
            return real_urlopen(req, timeout=timeout)  # 放行测试客户端的本地请求
        return FakeResp()

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    status, body, _ = server.request("POST", "/api/config/test", {
        "base_url": "https://api.x.com/v1", "api_key": "sk-test", "model_name": "m-test",
    })
    assert status == 200 and body["ok"] is True and body["model"] == "m-test"
    assert body["latency_ms"] >= 0


def test_history_and_review_endpoints(server, monkeypatch):
    monkeypatch.setattr("alphalith.journal.history",
                        lambda symbol=None, limit=50: [{"id": "ALH-1", "symbol": "600519.SS"}])
    monkeypatch.setattr("alphalith.journal.review",
                        lambda symbol=None: {"total": 1, "by_action": {"buy": 1}})
    status, body, _ = server.request("GET", "/api/history?symbol=600519&limit=10")
    assert status == 200 and body["total"] == 1
    assert body["history"][0]["id"] == "ALH-1"

    status, body, _ = server.request("GET", "/api/review")
    assert status == 200 and body["total"] == 1


def test_backtest_compare_dashboard_endpoints(server, monkeypatch):
    from alphalith import backtest as bt_mod
    from alphalith.backtest import run_backtest
    from alphalith.data import Bar

    bars = []
    price = 100.0
    for i in range(60):
        price *= 1.008 if i < 25 else (0.994 if i < 40 else 1.006)
        close = round(price * (0.998 if i % 2 else 1.002), 2)
        bars.append(Bar(date=f"2026-01-{i + 1:02d}", open=close * 0.998,
                        high=close * 1.01, low=close * 0.99, close=close,
                        volume=1_000_000 + i))
    monkeypatch.setattr(bt_mod, "load_history", lambda symbol, days=60: bars)
    real_result = run_backtest("600519", days=60, horizon=5, strategy="ma_cross")
    monkeypatch.setattr(bt_mod, "run_backtest", lambda *a, **k: real_result)

    status, body, _ = server.request("POST", "/api/backtest",
                                     {"symbol": "600519", "days": 60, "strategy": "ma_cross"})
    assert status == 200
    assert body["symbol"] == "600519.SS"

    # 多标的对比
    status, body, _ = server.request("POST", "/api/compare",
                                     {"symbols": ["600519", "NVDA"], "days": 60,
                                      "strategy": "ma_cross"})
    assert status == 200
    assert len(body["results"]) == 2
    assert "llm_review" in body

    # 单标的多策略对比
    monkeypatch.setattr("alphalith.llm.get_llm",
                        lambda: (_ for _ in ()).throw(RuntimeError("no llm")))
    status, body, _ = server.request("POST", "/api/compare", {
        "symbol": "600519", "strategy_a": "ma_cross", "strategy_b": "rsi",
    })
    assert status == 200 and len(body["results"]) == 2 and body["llm_review"] == ""

    monkeypatch.setattr("alphalith.dashboard.render_dashboard",
                        lambda cfg: f"<html>{','.join(cfg.symbols)}</html>")
    status, body, _ = server.request("POST", "/api/dashboard",
                                     {"symbols": "600519,NVDA"})
    assert status == 200 and "600519,NVDA" in body["html"]


def test_analyze_and_sse_endpoints(server, offline):
    status, body, _ = server.request("POST", "/api/analyze", {"symbol": ""})
    assert status == 400

    status, body, _ = server.request("POST", "/api/analyze",
                                     {"symbol": "600519", "depth": "quick"})
    assert status == 200
    assert body["action"] in ("buy", "sell", "hold")
    assert body["id"].startswith("ALH-")
    assert body["symbol"] == "600519.SS"
    assert "adp" in body and "fees" in body

    # SSE 流式接口
    status, text, headers = server.request("POST", "/api/analyze/stream",
                                           {"symbol": "600519", "depth": "quick",
                                            "persist": False})
    assert status == 200
    assert "text/event-stream" in headers.get("Content-Type", "")
    assert "event: progress" in text
    assert "event: done" in text
    assert "600519" in text


def test_start_gui_binds_and_serves(gui_paths, capsys):
    server, thread = gui.start_gui(port=0, open_browser=False)
    try:
        host, port = server.server_address[:2]
        assert port > 0
        client = Client(f"http://{host}:{port}")
        status, cfg, _ = client.request("GET", "/api/config")
        assert status == 200 and cfg["_version"] == gui.__version__
        assert gui.USERS_PATH.exists()  # 自动建默认管理员
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


# ══════════════ v0.8 Marketplace / v1.0 Trading & Docs ══════════════
def test_marketplace_endpoints(server, monkeypatch):
    status, body, _ = server.request("GET", "/api/marketplace/strategies")
    assert status == 200
    ids = {x["id"] for x in body["strategies"]}
    assert {"ma_cross", "golden_cross_volume", "rsi_reversal"} <= ids
    assert body["total"] == len(body["strategies"])
    sample = next(x for x in body["strategies"] if x["id"] == "golden_cross_volume")
    assert sample["source"] == "community" and sample["installed"] is False
    assert "rating" in sample and "rules" in sample

    status, body, _ = server.request("GET", "/api/marketplace/strategies?source=community&q=rsi")
    assert status == 200 and any(x["id"] == "rsi_reversal" for x in body["strategies"])
    assert all(x["source"] == "community" for x in body["strategies"])

    status, body, _ = server.request("POST", "/api/marketplace",
                                     {"action": "install", "id": "golden_cross_volume"})
    assert status == 200 and body["ok"] is True
    assert body["manifest"]["source"] == "installed" and body["manifest"]["id"] == "golden_cross_volume"
    status, body, _ = server.request("GET", "/api/marketplace/strategies?source=installed")
    assert [x["id"] for x in body["strategies"]] == ["golden_cross_volume"]
    assert body["strategies"][0]["installed"] is True

    status, body, _ = server.request("POST", "/api/marketplace",
                                     {"action": "rate", "id": "golden_cross_volume",
                                      "stars": 5, "comment": "稳"})
    assert status == 200 and body["rating"]["average"] == 5.0 and body["rating"]["count"] == 1
    status, body, _ = server.request("POST", "/api/marketplace",
                                     {"action": "rate", "id": "golden_cross_volume", "stars": "x"})
    assert status == 400
    status, body, _ = server.request("POST", "/api/marketplace",
                                     {"action": "rate", "id": "golden_cross_volume", "stars": 9})
    assert status == 400

    status, body, _ = server.request("POST", "/api/marketplace",
                                     {"action": "install", "id": "nope_strategy"})
    assert status == 400
    status, body, _ = server.request("POST", "/api/marketplace", {"action": "install"})
    assert status == 400
    status, body, _ = server.request("POST", "/api/marketplace",
                                     {"action": "uninstall", "id": "golden_cross_volume"})
    assert status == 200 and body["ok"] is True
    status, body, _ = server.request("POST", "/api/marketplace",
                                     {"action": "uninstall", "id": "golden_cross_volume"})
    assert status == 404

    monkeypatch.setattr("alphalith.marketplace.refresh_registry", lambda url=None: [])
    status, body, _ = server.request("POST", "/api/marketplace", {"action": "refresh"})
    assert status == 200 and body["ok"] is True and body["count"] == 0
    status, body, _ = server.request("POST", "/api/marketplace", {"action": "bogus"})
    assert status == 400


def test_trading_endpoints(server, monkeypatch):
    import alphalith.trading as tr

    monkeypatch.setattr(tr, "quote_price", lambda symbol: 10.0)

    status, body, _ = server.request("POST", "/api/trading",
                                     {"action": "init", "account": "guiacc", "cash": 100000})
    assert status == 200 and body["account"]["name"] == "guiacc" and body["account"]["cash"] == 100000

    status, body, _ = server.request("GET", "/api/trading?account=guiacc")
    assert status == 200 and body["summary"]["equity"] == 100000
    assert body["positions"] == [] and body["orders"] == []
    assert body["config"]["max_position_pct"] == 0.3

    status, body, _ = server.request("POST", "/api/trading", {
        "action": "order", "account": "guiacc", "symbol": "600519",
        "side": "buy", "qty": 100, "price": 10.0,
    })
    assert status == 200 and body["ok"] is True and body["order"]["status"] == "filled"
    status, body, _ = server.request("POST", "/api/trading", {
        "action": "order", "account": "guiacc", "symbol": "600519",
        "side": "sell", "qty": 100, "price": 11.0,
    })
    assert status == 200 and body["ok"] is False and "T+1" in body["order"]["note"]

    status, body, _ = server.request("POST", "/api/trading", {
        "action": "order", "account": "guiacc", "symbol": "600519", "side": "hold", "qty": 100})
    assert status == 400
    status, body, _ = server.request("POST", "/api/trading", {
        "action": "order", "account": "guiacc", "side": "buy", "qty": 100})
    assert status == 400
    status, body, _ = server.request("POST", "/api/trading", {
        "action": "order", "account": "guiacc", "symbol": "600519", "side": "buy", "qty": "abc"})
    assert status == 400

    status, body, _ = server.request("POST", "/api/trading", {
        "action": "order", "account": "guiacc", "symbol": "600519",
        "side": "buy", "qty": 100, "limit_price": 5.0,
    })
    assert status == 200 and body["ok"] is True and body["order"]["status"] == "open"
    oid = body["order"]["id"]
    status, body, _ = server.request("POST", "/api/trading",
                                     {"action": "cancel", "account": "guiacc", "order_id": oid})
    assert status == 200 and body["ok"] is True
    status, body, _ = server.request("POST", "/api/trading",
                                     {"action": "cancel", "account": "guiacc", "order_id": oid})
    assert status == 404
    status, body, _ = server.request("POST", "/api/trading",
                                     {"action": "cancel", "account": "guiacc"})
    assert status == 400

    status, body, _ = server.request("POST", "/api/trading", {
        "action": "config", "account": "guiacc",
        "updates": {"max_position_pct": 0.5, "enforce_t1": False},
    })
    assert status == 200 and body["config"]["max_position_pct"] == 0.5
    assert body["config"]["enforce_t1"] is False
    status, body, _ = server.request("POST", "/api/trading",
                                     {"action": "config", "account": "guiacc", "updates": "bad"})
    assert status == 400
    status, body, _ = server.request("POST", "/api/trading",
                                     {"action": "config", "account": "guiacc", "updates": {"nope": 1}})
    assert status == 400
    status, body, _ = server.request("POST", "/api/trading",
                                     {"action": "kill", "account": "guiacc", "on": True})
    assert status == 200 and body["config"]["kill_switch"] is True

    # WebhookBroker 实盘桥接分支
    calls = {}

    class FakeBroker:
        def __init__(self, url, account="default", secret=""):
            calls["init"] = (url, account, secret)

        def submit_order(self, symbol, side, quantity, **kw):
            calls["order"] = (symbol, side, quantity, kw)
            return {"ok": True, "order_id": "GW1", "status": "filled",
                    "filled_price": 10.0, "filled_qty": quantity, "message": "accepted"}

    monkeypatch.setattr(tr, "WebhookBroker", FakeBroker)
    status, body, _ = server.request("POST", "/api/trading", {
        "action": "order", "account": "guiacc", "symbol": "NVDA",
        "side": "buy", "qty": 10, "broker_url": "http://gw/order", "secret": "sec",
    })
    assert status == 200 and body["ok"] is True and body["result"]["order_id"] == "GW1"
    assert calls["init"] == ("http://gw/order", "guiacc", "sec")
    assert calls["order"][0] == "NVDA" and calls["order"][1] == "buy"

    # WebhookBroker 实盘桥接分支
    calls = {}

    class FakeBroker:
        def __init__(self, url, account="default", secret=""):
            calls["init"] = (url, account, secret)

        def submit_order(self, symbol, side, quantity, **kw):
            calls["order"] = (symbol, side, quantity, kw)
            return {"ok": True, "order_id": "GW1", "status": "filled",
                    "filled_price": 10.0, "filled_qty": quantity, "message": "accepted"}

    monkeypatch.setattr(tr, "WebhookBroker", FakeBroker)
    status, body, _ = server.request("POST", "/api/trading", {
        "action": "order", "account": "guiacc", "symbol": "NVDA",
        "side": "buy", "qty": 10, "broker_url": "http://gw/order", "secret": "sec",
    })
    assert status == 200 and body["ok"] is True and body["result"]["order_id"] == "GW1"
    assert calls["init"] == ("http://gw/order", "guiacc", "sec")
    assert calls["order"][0] == "NVDA" and calls["order"][1] == "buy"

    # 止盈触发自动卖出
    monkeypatch.setattr(tr, "quote_price", lambda symbol: 13.0)
    status, body, _ = server.request("POST", "/api/trading",
                                     {"action": "exits", "account": "guiacc"})
    assert status == 200 and len(body["results"]) == 1
    assert body["results"][0]["trigger"] == "take_profit" and body["results"][0]["executed"] is True

    # 策略信号执行
    status, body, _ = server.request("POST", "/api/trading",
                                     {"action": "kill", "account": "guiacc", "on": False})
    assert status == 200 and body["config"]["kill_switch"] is False
    monkeypatch.setattr(tr, "quote_price", lambda symbol: 10.0)
    monkeypatch.setattr(tr, "decide_for_symbol", lambda *a, **k: {
        "action": "buy", "confidence": 0.8, "reason": "sig"})
    status, body, _ = server.request("POST", "/api/trading", {
        "action": "run", "account": "guiacc", "symbols": "600519 NVDA",
        "strategy": "unit", "days": 30,
    })
    assert status == 200 and len(body["results"]) == 2
    assert body["results"][0]["executed"] is True
    status, body, _ = server.request("POST", "/api/trading",
                                     {"action": "run", "account": "guiacc", "symbols": "  "})
    assert status == 400
    status, body, _ = server.request("POST", "/api/trading", {"action": "bogus"})
    assert status == 400


def test_docs_endpoint(server, monkeypatch):
    status, body, _ = server.request("GET", "/api/docs")
    assert status == 200 and body["lang"] == "zh" and body["page"] == "index"
    assert {x["code"] for x in body["langs"]} == {"zh", "en", "ja"}
    assert "<h1" in body["html"] and "Alphalith" in body["html"]

    status, body, _ = server.request("GET", "/api/docs?lang=en&page=trading")
    assert status == 200 and body["lang"] == "en" and body["page"] == "trading"
    assert "<h1" in body["html"]

    status, body, _ = server.request("GET", "/api/docs?lang=ja&page=marketplace")
    assert status == 200 and body["lang"] == "ja" and body["page"] == "marketplace"

    status, body, _ = server.request("GET", "/api/docs?lang=xx")
    assert status == 400
    status, body, _ = server.request("GET", "/api/docs?lang=zh&page=nope")
    assert status == 400

    monkeypatch.setattr("alphalith.docs_site.available_langs", lambda: [])
    status, body, _ = server.request("GET", "/api/docs")
    assert status == 404


def test_static_gui_has_v08_v10_pages(server):
    status, html, _ = server.request("GET", "/")
    assert status == 200
    for page_id in ("page-marketplace", "page-trading", "page-docs"):
        assert f'id="{page_id}"' in html
    for nav in ("marketplace", "trading", "docs"):
        assert f'data-page="{nav}"' in html
    for fn in ("loadMarketplace", "installStrategy", "backtestMarketStrategy",
               "loadTrading", "tradeOrder", "runTradingSignals", "loadDocs"):
        assert f"function {fn}" in html
    assert "v1.0.0" in html
