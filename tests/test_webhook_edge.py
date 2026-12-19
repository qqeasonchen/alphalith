"""TradingView Webhook 边界与错误路径补测：解析 / 存储容错 / HTTP 服务细节。"""
import io
import json
import socket
import urllib.error
import urllib.request

import pytest

import alphalith.webhook as wh
from alphalith.webhook import (
    WebhookConfig,
    WebhookEvent,
    WebhookPayloadError,
    format_webhook_alert,
    normalize_tradingview_symbol,
    parse_tradingview_payload,
)


def _http(url, data=None, headers=None, method=None):
    hdrs = dict(headers or {})
    body = None
    if data is not None:
        body = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
        hdrs.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            raw = resp.read()
            return (
                resp.status,
                json.loads(raw.decode("utf-8")) if raw else {},
                dict(resp.headers),
            )
    except urllib.error.HTTPError as e:
        raw = e.read()
        return (
            e.code,
            json.loads(raw.decode("utf-8")) if raw else {},
            dict(e.headers),
        )


def _raw_http(host: str, port: int, raw: bytes):
    with socket.create_connection((host, port), timeout=5) as s:
        s.sendall(raw)
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = s.recv(4096)
            if not chunk:
                break
            buf += chunk
        head, _, rest = buf.partition(b"\r\n\r\n")
        status = int(head.split(b" ")[1])
        content_length = 0
        for line in head.decode("latin-1").split("\r\n")[1:]:
            if line.lower().startswith("content-length:"):
                content_length = int(line.split(":", 1)[1].strip())
        while len(rest) < content_length:
            chunk = s.recv(4096)
            if not chunk:
                break
            rest += chunk
        return status, rest[:content_length].decode("utf-8", "replace")


# ─────────────────────── 解析边界 ───────────────────────
def test_normalize_symbol_edge_cases():
    with pytest.raises(WebhookPayloadError, match="缺少代码"):
        normalize_tradingview_symbol("SSE:")
    with pytest.raises(WebhookPayloadError, match="缺少代码"):
        normalize_tradingview_symbol("SSE:   ")
    assert normalize_tradingview_symbol("HKEX:ABC") == "ABC.HK"
    assert normalize_tradingview_symbol("HKEX:0") == "0000.HK"
    assert normalize_tradingview_symbol("HK:700") == "0700.HK"


def test_to_float_edge_cases():
    assert wh._to_float(None) is None
    assert wh._to_float("") is None
    assert wh._to_float("N/A") is None
    assert wh._to_float(object()) is None
    assert wh._to_float("1,234.5") == pytest.approx(1234.5)
    assert wh._to_float(12) == 12.0


def test_parse_payload_broken_json_string_and_inner_message():
    # 以 { 开头但不是合法 JSON → 退化为纯文本告警解析
    ev = parse_tradingview_payload('{NASDAQ:NVDA buy')
    assert ev.symbol == "NASDAQ:NVDA"
    assert ev.action == "buy"

    # message 字段是坏 JSON 时忽略内层 JSON，保留外层字段
    ev2 = parse_tradingview_payload({"symbol": "NVDA", "message": "{broken"})
    assert ev2.symbol == "NVDA"
    assert ev2.action == "alert"


# ─────────────────────── 存储容错 ───────────────────────
def test_db_path_default_home(monkeypatch):
    monkeypatch.delenv("ALPHALITH_WEBHOOK_DB_PATH", raising=False)
    p = wh._db_path()
    assert p.name == "webhook.db"
    assert p.parent.name == ".alphalith"


def test_save_and_list_events_db_failure_graceful(monkeypatch):
    ev = WebhookEvent(
        id="WH-EDGE1", received_at="2026-12-19T12:00:00+00:00", symbol="600519.SS",
    )

    def boom():
        raise RuntimeError("db locked")

    monkeypatch.setattr(wh, "_connect", boom)
    assert wh.save_event(ev) is False
    assert wh.list_events() == []


def test_pct_helper_and_format_interval():
    assert wh._pct(110, 100) == pytest.approx(10.0)
    assert wh._pct(1, 0) == 0.0
    ev = WebhookEvent(
        id="WH-EDGE2", received_at="2026-12-19T12:00:00+00:00",
        symbol="600519.SS", raw_symbol="SSE:600519", action="buy", interval="1h",
    )
    text = format_webhook_alert(ev)
    assert "周期：1h" in text


# ─────────────────────── HTTP 服务细节 ───────────────────────
@pytest.fixture
def edge_server():
    logs = []
    cfg = WebhookConfig(host="127.0.0.1", port=0, secret="", analyze=False)
    server, _thread = wh.run_webhook_server(
        cfg, analyzer=None, notifier=None, log_fn=logs.append,
    )
    host, port = server.server_address[:2]
    yield {
        "base": f"http://{host}:{port}",
        "server": server,
        "logs": logs,
        "host": host,
        "port": port,
    }
    server.shutdown()
    server.server_close()


def test_options_logging_and_health(edge_server):
    base = edge_server["base"]
    code, body, headers = _http(base + "/webhook/tradingview", method="OPTIONS")
    assert code == 204
    assert headers.get("Access-Control-Allow-Origin") == "*"
    assert headers.get("Access-Control-Allow-Methods") == "GET, POST, OPTIONS"
    assert "X-Webhook-Secret" in headers.get("Access-Control-Allow-Headers", "")

    edge_server["logs"].clear()
    code, body, _ = _http(base + "/health")
    assert code == 200
    assert any("GET /health" in line for line in edge_server["logs"])


def test_get_alerts_invalid_limit_falls_back(edge_server):
    code, body, _ = _http(edge_server["base"] + "/alerts?limit=not-a-number")
    assert code == 200 and body["ok"] is True
    assert body["count"] == 0


def test_post_oversized_body_413_raw(edge_server):
    raw = (
        "POST /webhook/tradingview HTTP/1.1\r\n"
        f"Host: {edge_server['host']}:{edge_server['port']}\r\n"
        "Content-Type: application/json\r\n"
        f"Content-Length: {wh.MAX_BODY_BYTES + 1}\r\n"
        "Connection: close\r\n\r\n"
    ).encode()
    status, body = _raw_http(edge_server["host"], edge_server["port"], raw)
    assert status == 413
    assert "请求体过大" in json.loads(body)["error"]


def test_webhook_read_body_edges_direct():
    class _H:
        def __init__(self, headers):
            self.headers = headers
            self.rfile = io.BytesIO(b"")

    # 非法 Content-Length 视为 0
    assert wh.WebhookHandler._read_body(_H({"Content-Length": "bogus"})) == b""
    with pytest.raises(WebhookPayloadError, match="请求体过大"):
        wh.WebhookHandler._read_body(
            _H({"Content-Length": str(wh.MAX_BODY_BYTES + 1)})
        )
    h = _H({"Content-Length": "4"})
    h.rfile = io.BytesIO(b"abcd")
    assert wh.WebhookHandler._read_body(h) == b"abcd"
