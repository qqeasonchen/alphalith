"""v0.6 TradingView Webhook 离线测试：解析 / secret / 存储 / 处理 / HTTP 服务。"""
import json
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest

from alphalith.market import Market, UnknownSymbolError
from alphalith.schema import Decision, FeeBreakdown
from alphalith.webhook import (
    WebhookConfig,
    WebhookEvent,
    WebhookPayloadError,
    check_secret,
    format_webhook_alert,
    list_events,
    normalize_tradingview_symbol,
    parse_tradingview_payload,
    process_event,
    save_event,
)


# ─────────────────────── 标的归一化 ───────────────────────
@pytest.mark.parametrize(
    "raw,expected",
    [
        ("NASDAQ:NVDA", "NASDAQ:NVDA"),
        ("nasdaq:aapl", "NASDAQ:AAPL"),
        ("NYSE:IBM", "NYSE:IBM"),
        ("AMEX:SPY", "NASDAQ:SPY"),
        ("SSE:600519", "600519"),
        ("SHSE:600519", "600519"),
        ("SZSE:000001", "000001"),
        ("HKEX:700", "0700.HK"),
        ("HKEX:0700", "0700.HK"),
        ("HKEX:9988", "9988.HK"),
        ("600519", "600519"),
        ("0700.HK", "0700.HK"),
        ("600519.SS", "600519.SS"),
        ("NVDA", "NVDA"),
    ],
)
def test_normalize_symbol(raw, expected):
    assert normalize_tradingview_symbol(raw) == expected


def test_normalize_symbol_errors():
    with pytest.raises(WebhookPayloadError):
        normalize_tradingview_symbol("")
    with pytest.raises(WebhookPayloadError) as ei:
        normalize_tradingview_symbol("BINANCE:BTCUSDT")
    assert "不支持的交易所" in str(ei.value)
    with pytest.raises(WebhookPayloadError) as ei2:
        normalize_tradingview_symbol("{{ticker}}")
    assert "占位符" in str(ei2.value)


# ─────────────────────── 负载解析 ───────────────────────
def test_parse_json_alert():
    ev = parse_tradingview_payload({
        "symbol": "NASDAQ:NVDA",
        "action": "buy",
        "price": "145.2",
        "strategy": "MA Cross",
        "interval": "15",
        "message": "金叉突破",
    })
    assert isinstance(ev, WebhookEvent)
    assert ev.id.startswith("WH-")
    assert ev.source == "tradingview"
    assert ev.symbol == "NASDAQ:NVDA"
    assert ev.raw_symbol == "NASDAQ:NVDA"
    assert ev.action == "buy"
    assert ev.price == pytest.approx(145.2)
    assert ev.strategy == "MA Cross"
    assert ev.interval == "15"
    assert ev.message == "金叉突破"


def test_parse_strategy_order_fields():
    ev = parse_tradingview_payload({
        "ticker": "SSE:600519",
        "strategy.order.action": "sell",
        "order_price": 1580.5,
    })
    assert ev.symbol == "600519"
    assert ev.raw_symbol == "SSE:600519"
    assert ev.action == "sell"
    assert ev.price == pytest.approx(1580.5)


def test_parse_nested_strategy_dict():
    ev = parse_tradingview_payload({
        "symbol": "HKEX:700",
        "strategy": {"name": "Trend", "order": {"action": "long"}},
    })
    assert ev.symbol == "0700.HK"
    assert ev.action == "buy"
    assert ev.strategy == "Trend"


def test_parse_json_string_body_and_inner_message():
    outer = json.dumps({
        "symbol": "600519",
        "message": json.dumps({"action": "sell", "price": 1500, "note": "顶背离"}),
    })
    ev = parse_tradingview_payload(outer)
    assert ev.symbol == "600519"
    assert ev.action == "sell"
    assert ev.price == pytest.approx(1500.0)
    assert ev.message == "顶背离"


def test_parse_plain_text_alert():
    ev = parse_tradingview_payload("NASDAQ:NVDA buy @ 145.2")
    assert ev.symbol == "NASDAQ:NVDA"
    assert ev.action == "buy"
    assert ev.price == pytest.approx(145.2)
    assert ev.message == "NASDAQ:NVDA buy @ 145.2"


def test_parse_plain_alert_without_action_is_alert():
    ev = parse_tradingview_payload("SSE:600519 price alert 1600")
    assert ev.symbol == "600519"
    assert ev.action == "alert"


def test_parse_missing_symbol_raises():
    with pytest.raises(WebhookPayloadError):
        parse_tradingview_payload({"action": "buy", "price": 100})
    with pytest.raises(WebhookPayloadError):
        parse_tradingview_payload({"foo": "bar"})
    with pytest.raises(WebhookPayloadError):
        parse_tradingview_payload(12345)  # type: ignore[arg-type]


# ─────────────────────── secret 校验 ───────────────────────
def test_check_secret():
    assert check_secret("", query={}, headers={}, payload={}) is True
    assert check_secret("abc", query={"secret": "abc"}) is True
    assert check_secret("abc", headers={"X-Webhook-Secret": "abc"}) is True
    assert check_secret("abc", payload={"secret": "abc"}) is True
    assert check_secret("abc", query={"secret": "wrong"}) is False
    assert check_secret("abc", query={}, headers={}, payload={}) is False


# ─────────────────────── 存储 ───────────────────────
def test_save_and_list_events():
    ev = WebhookEvent(
        id="WH-TEST0001", received_at="2026-12-19T12:00:00+00:00",
        symbol="600519.SS", raw_symbol="SSE:600519", action="buy",
        price=1580.0, strategy="test", interval="1h", message="hi",
        raw={"symbol": "SSE:600519"},
    )
    assert save_event(ev, decision_id="ALH-1", analysis={"action": "buy"}) is True
    rows = list_events(limit=10)
    assert len(rows) == 1
    r = rows[0]
    assert r["id"] == "WH-TEST0001"
    assert r["symbol"] == "600519.SS"
    assert r["action"] == "buy"
    assert r["processed"] == 1
    assert r["decision_id"] == "ALH-1"
    # 按 symbol 过滤
    assert list_events(symbol="600519.SS") != []
    assert list_events(symbol="NASDAQ:NVDA") == []


def test_list_events_empty():
    assert list_events() == []


# ─────────────────────── process_event ───────────────────────
def _fake_decision(symbol="600519.SS"):
    return Decision(
        symbol=symbol, market=Market.A_STOCK, currency="CNY",
        action="buy", confidence=0.72,
        entry_price=1500.0, stop_loss=1455.0, take_profit=1590.0,
        suggested_shares=100, reasoning="测试综合看多",
        fees=FeeBreakdown(total=6.5, breakeven_pct=0.004),
        id="ALH-WHTEST0001",
    )


def test_process_event_with_analysis_and_notifier():
    ev = parse_tradingview_payload({"symbol": "SSE:600519", "action": "buy", "price": "1500"})
    calls = {}
    sent = []

    def fake_analyzer(symbol, depth="quick", persist=False):
        calls.update(symbol=symbol, depth=depth, persist=persist)
        return _fake_decision()

    res = process_event(
        ev, analyze=True, depth="standard", persist=False,
        analyzer=fake_analyzer, notifier=sent.append,
    )
    assert res["ok"] is True
    assert res["notify"] is True
    assert calls == {"symbol": "600519.SS", "depth": "standard", "persist": False}
    # 归一化了 symbol
    assert res["event"]["symbol"] == "600519.SS"
    assert res["analysis"]["action"] == "buy"
    assert res["analysis"]["id"] == "ALH-WHTEST0001"
    assert res["analysis"]["confidence"] == pytest.approx(0.72)
    # 通知文本
    assert len(sent) == 1
    text = sent[0]
    assert "TradingView 告警" in text and "600519.SS" in text
    assert "投研委员会：买入" in text
    # 落库
    rows = list_events()
    assert len(rows) == 1
    assert rows[0]["decision_id"] == "ALH-WHTEST0001"
    assert rows[0]["processed"] == 1


def test_process_event_unknown_symbol():
    ev = parse_tradingview_payload({"symbol": "不存在的公司名", "action": "buy"})
    res = process_event(ev)
    assert res["ok"] is False
    assert "无法识别" in res["error"]
    rows = list_events()
    assert len(rows) == 1
    assert rows[0]["error"]


def test_process_event_analyzer_failure_isolated():
    ev = parse_tradingview_payload({"symbol": "NVDA"})

    def boom(*a, **k):
        raise RuntimeError("llm down")

    res = process_event(ev, analyze=True, analyzer=boom)
    assert res["ok"] is True
    assert "分析失败" in res["analysis_error"]
    assert "llm down" in res["analysis_error"]
    assert list_events()[0]["error"].startswith("分析失败")


def test_process_event_notifier_failure_isolated():
    ev = parse_tradingview_payload({"symbol": "NVDA"})

    def bad_notify(text):
        raise RuntimeError("telegram timeout")

    res = process_event(ev, analyze=False, notifier=bad_notify)
    assert res["ok"] is True
    assert res["notify"] is False
    assert "telegram timeout" in res["notify_error"]


def test_format_webhook_alert_variants():
    ev = parse_tradingview_payload({"symbol": "HKEX:700", "action": "sell", "price": 300})
    text = format_webhook_alert(ev)
    assert "卖出信号" in text and "300" in text
    ev2 = parse_tradingview_payload({"symbol": "NVDA"})
    text2 = format_webhook_alert(ev2, error="boom")
    assert "价格提醒" in text2 and "boom" in text2


# ─────────────────────── HTTP 服务集成 ───────────────────────
def _http(url, data=None, headers=None, method=None):
    body = None
    hdrs = dict(headers or {})
    if data is not None:
        body = data if isinstance(data, bytes) else str(data).encode("utf-8")
        if not isinstance(data, bytes):
            hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


@pytest.fixture
def webhook_server():
    from alphalith.webhook import run_webhook_server

    notified = []

    def fake_analyzer(symbol, depth="quick", persist=False):
        return _fake_decision(symbol)

    cfg = WebhookConfig(
        host="127.0.0.1", port=0, secret="s3cret",
        depth="quick", analyze=True, persist=False,
    )
    server, thread = run_webhook_server(
        cfg, analyzer=fake_analyzer, notifier=notified.append,
    )
    host, port = server.server_address[:2]
    yield {"base": f"http://{host}:{port}", "server": server, "notified": notified}
    server.shutdown()
    server.server_close()


def test_http_health(webhook_server):
    code, body = _http(webhook_server["base"] + "/health")
    assert code == 200
    assert body["status"] == "ok"
    assert body["service"] == "alphalith-webhook"
    from alphalith import __version__
    assert body["version"] == __version__
    assert body["secret_required"] is True


def test_http_requires_secret(webhook_server):
    base = webhook_server["base"]
    payload = {"symbol": "SSE:600519", "action": "buy"}
    code, body = _http(base + "/webhook/tradingview", json.dumps(payload))
    assert code == 401 and body["ok"] is False
    code, body = _http(
        base + "/webhook/tradingview", json.dumps(payload),
        headers={"X-Webhook-Secret": "wrong"},
    )
    assert code == 401
    code, body = _http(base + "/alerts")
    assert code == 401


def test_http_webhook_post_query_secret(webhook_server):
    base = webhook_server["base"]
    payload = {"symbol": "SSE:600519", "action": "buy", "price": "1500", "strategy": "S1"}
    code, body = _http(
        base + "/webhook/tradingview?secret=s3cret", json.dumps(payload),
    )
    assert code == 200
    assert body["ok"] is True
    assert body["event"]["symbol"] == "600519.SS"
    assert body["analysis"]["action"] == "buy"
    assert body["notify"] is True
    assert len(webhook_server["notified"]) == 1
    assert "TradingView 告警" in webhook_server["notified"][0]

    # /alerts 列出记录
    code, alerts = _http(base + "/alerts?secret=s3cret&limit=5")
    assert code == 200
    assert alerts["count"] == 1
    assert alerts["events"][0]["symbol"] == "600519.SS"


def test_http_webhook_header_secret_plain_text(webhook_server):
    base = webhook_server["base"]
    code, body = _http(
        base + "/webhook/tradingview", "NASDAQ:NVDA sell @ 145.0",
        headers={"X-Webhook-Secret": "s3cret", "Content-Type": "text/plain"},
    )
    assert code == 200
    assert body["ok"] is True
    assert body["event"]["symbol"] == "NASDAQ:NVDA"
    assert body["event"]["action"] == "sell"
    assert body["event"]["price"] == pytest.approx(145.0)
    assert body["analysis"]["symbol"] == "NASDAQ:NVDA"


def test_http_webhook_bad_payloads(webhook_server):
    base = webhook_server["base"]
    code, body = _http(
        base + "/webhook/tradingview?secret=s3cret",
        json.dumps({"action": "buy"}),
    )
    assert code == 400 and "缺少标的" in body["error"]

    code, body = _http(
        base + "/webhook/tradingview?secret=s3cret",
        json.dumps({"symbol": "BINANCE:BTCUSDT"}),
    )
    assert code == 400 and "不支持的交易所" in body["error"]

    code, body = _http(base + "/webhook/tradingview?secret=s3cret", "")
    assert code == 400

    code, body = _http(base + "/nope", json.dumps({}))
    assert code == 404
    code, body = _http(base + "/nope")
    assert code == 404


def test_http_webhook_no_secret_config():
    from alphalith.webhook import run_webhook_server

    cfg = WebhookConfig(port=0, secret="", analyze=False)
    server, _thread = run_webhook_server(cfg)
    host, port = server.server_address[:2]
    base = f"http://{host}:{port}"
    try:
        code, health = _http(base + "/health")
        assert code == 200 and health["secret_required"] is False
        code, body = _http(
            base + "/webhook/tradingview",
            json.dumps({"symbol": "NVDA", "action": "buy"}),
        )
        assert code == 200 and body["ok"] is True
        assert "analysis" not in body
        code, body2 = _http(
            base + "/webhook/tradingview",
            json.dumps({"symbol": "NVDA", "secret": "any"}),
        )
        assert code == 200
    finally:
        server.shutdown()
        server.server_close()


def test_http_unknown_symbol_event_is_accepted(webhook_server):
    base = webhook_server["base"]
    code, body = _http(
        base + "/webhook/tradingview?secret=s3cret",
        json.dumps({"symbol": "不存在的公司名", "action": "buy"}),
    )
    # 负载可解析 → 200，但 ok=false 且错误落库
    assert code == 200
    assert body["ok"] is False
    assert "无法识别" in body["error"]


def test_http_webhook_offline_end_to_end(offline):
    """真实 analyze() + StubLLM 的端到端告警处理（无网络）。"""
    from alphalith.webhook import run_webhook_server

    cfg = WebhookConfig(port=0, secret="", depth="quick", analyze=True, persist=False)
    server, _thread = run_webhook_server(cfg)
    host, port = server.server_address[:2]
    base = f"http://{host}:{port}"
    try:
        code, body = _http(
            base + "/webhook/tradingview",
            json.dumps({"symbol": "SSE:600519", "action": "buy", "price": "1500"}),
        )
        assert code == 200
        assert body["ok"] is True
        assert body["event"]["symbol"] == "600519.SS"
        analysis = body["analysis"]
        assert analysis["symbol"] == "600519.SS"
        assert analysis["action"] in ("buy", "sell", "hold")
        assert analysis["id"].startswith("ALH-")
        code, alerts = _http(base + "/alerts?limit=1")
        assert code == 200 and alerts["count"] == 1
    finally:
        server.shutdown()
        server.server_close()
