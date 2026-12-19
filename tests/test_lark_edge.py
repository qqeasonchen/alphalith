"""Lark / 飞书 Bot 边界与错误路径补测：HTTP 传输 / token / 卡片路由 / 事件解析 / 回调服务。"""
import io
import json
import socket
import time
import urllib.error
import urllib.request

import pytest

import alphalith.lark as lk
from alphalith.lark import (
    LarkBot,
    LarkConfig,
    LarkError,
    LarkMessage,
    compute_event_signature,
)

ENC_KEY = "feishu-test-encrypt-key"


# ─────────────────────── 测试助手 ───────────────────────
class _Resp:
    def __init__(self, body: bytes):
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(code: int, body: bytes, url: str = "https://example.test/api"):
    return urllib.error.HTTPError(url, code, "err", {}, io.BytesIO(body))


def _ok_transport(url, payload, headers):
    if "tenant_access_token" in url:
        return {"code": 0, "tenant_access_token": "tok", "expire": 7200}
    return {"code": 0, "data": {"message_id": "om_1"}}


class _FakeBot:
    def __init__(self):
        self.sent = []

    def send_text(self, text, receive_id=None, receive_id_type=None):
        self.sent.append(("text", receive_id, text))
        return {"message_id": "om_1"}

    def send_card(self, title, markdown, receive_id=None, receive_id_type=None, template="blue"):
        self.sent.append(("card", receive_id, f"{title}|{markdown}"))
        return {"message_id": "om_2"}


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


# ─────────────────────── 配置与 ID 类型 ───────────────────────
def test_detect_receive_id_type_fallback():
    assert lk.detect_receive_id_type("12345") == "chat_id"
    assert lk.detect_receive_id_type("   ") == "chat_id"
    assert lk.detect_receive_id_type("oc_1", "open_id") == "open_id"


# ─────────────────────── 默认 HTTP 传输 _post_json ───────────────────────
def test_post_json_success_and_none_payload(monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=20):
        seen["url"] = req.full_url
        seen["method"] = req.get_method()
        seen["payload"] = json.loads(req.data.decode("utf-8"))
        seen["timeout"] = timeout
        seen["ctype"] = req.get_header("Content-type")
        seen["extra"] = req.get_header("X-extra")
        return _Resp(b'{"code": 0, "tenant_access_token": "tok"}')

    monkeypatch.setattr(lk.urllib.request, "urlopen", fake_urlopen)
    out = lk._post_json("https://example.test/x", None, {"X-Extra": "1"}, timeout=7)
    assert out["tenant_access_token"] == "tok"
    assert seen["url"] == "https://example.test/x"
    assert seen["method"] == "POST"
    assert seen["payload"] == {}
    assert seen["timeout"] == 7
    assert "application/json" in seen["ctype"]
    assert seen["extra"] == "1"


def test_post_json_http_error_with_json_body_returned(monkeypatch):
    def fake_urlopen(req, timeout=20):
        raise _http_error(400, b'{"code": 400, "msg": "bad"}')

    monkeypatch.setattr(lk.urllib.request, "urlopen", fake_urlopen)
    assert lk._post_json("https://example.test/x", {}, {}) == {"code": 400, "msg": "bad"}


def test_post_json_http_error_non_json_raises(monkeypatch):
    def fake_urlopen(req, timeout=20):
        raise _http_error(502, b"<html>bad gateway</html>")

    monkeypatch.setattr(lk.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(LarkError, match="HTTP 502") as ei:
        lk._post_json("https://example.test/x", {}, {})
    assert "bad gateway" in str(ei.value)


def test_post_json_network_error(monkeypatch):
    def fake_urlopen(req, timeout=20):
        raise urllib.error.URLError("dns fail")

    monkeypatch.setattr(lk.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(LarkError, match="网络错误"):
        lk._post_json("https://example.test/x", {}, {})


def test_post_json_invalid_json_and_non_dict(monkeypatch):
    monkeypatch.setattr(
        lk.urllib.request, "urlopen",
        lambda req, timeout=20: _Resp(b"<html>oops</html>"),
    )
    with pytest.raises(LarkError, match="不是合法 JSON"):
        lk._post_json("https://example.test/x", {}, {})

    monkeypatch.setattr(
        lk.urllib.request, "urlopen",
        lambda req, timeout=20: _Resp(b"[1, 2, 3]"),
    )
    with pytest.raises(LarkError, match="响应格式异常"):
        lk._post_json("https://example.test/x", {}, {})


# ─────────────────────── token 与 API 调用边界 ───────────────────────
def test_token_response_format_and_missing_token():
    bot = LarkBot(LarkConfig(app_id="a", app_secret="s"), transport=lambda u, p, h: "oops")
    with pytest.raises(LarkError, match="获取 tenant_access_token 响应异常"):
        bot.get_tenant_access_token()

    bot2 = LarkBot(LarkConfig(app_id="a", app_secret="s"), transport=lambda u, p, h: {"code": 0})
    with pytest.raises(LarkError, match="响应缺少 tenant_access_token"):
        bot2.get_tenant_access_token()


def test_api_call_non_dict_and_error_code():
    def tr_non_dict(url, payload, headers):
        if "tenant_access_token" in url:
            return {"code": 0, "tenant_access_token": "tok", "expire": 7200}
        return ["not", "a", "dict"]

    bot = LarkBot(
        LarkConfig(app_id="a", app_secret="s", receive_id="oc_1"), transport=tr_non_dict
    )
    with pytest.raises(LarkError, match="API 响应格式异常"):
        bot.send_text("hi")

    def tr_err(url, payload, headers):
        if "tenant_access_token" in url:
            return {"code": 0, "tenant_access_token": "tok", "expire": 7200}
        return {"code": 40003, "msg": "invalid param"}

    bot2 = LarkBot(
        LarkConfig(app_id="a", app_secret="s", receive_id="oc_1"), transport=tr_err
    )
    with pytest.raises(LarkError, match="40003") as ei:
        bot2.send_text("hi")
    assert "invalid param" in str(ei.value)


def test_send_card_without_receive_id():
    bot = LarkBot(
        LarkConfig(app_id="a", app_secret="s"), transport=lambda u, p, h: {"code": 0}
    )
    with pytest.raises(LarkError, match="缺少接收方"):
        bot.send_card("标题", "正文")


# ─────────────────────── 自定义机器人 webhook 边界 ───────────────────────
def test_webhook_result_format_and_missing_url():
    with pytest.raises(LarkError, match="自定义机器人响应格式异常"):
        LarkBot._check_webhook_result("oops")

    bot = LarkBot(LarkConfig(webhook_url=""), transport=lambda u, p, h: {"code": 0})
    with pytest.raises(LarkError, match="缺少 webhook_url"):
        bot.send_webhook_card("标题", "正文")


def test_send_routes_card_variants():
    bot = LarkBot(
        LarkConfig(app_id="a", app_secret="s", receive_id="oc_1"), transport=_ok_transport
    )
    calls = {}

    def fake_send_card(title, markdown, **kw):
        calls["card"] = (title, markdown, kw)
        return {"route": "app_card"}

    bot.send_card = fake_send_card
    assert bot.send("正文", card_title="标题", template="red", receive_id_type="chat_id") == {
        "route": "app_card"
    }
    assert calls["card"] == (
        "标题", "正文",
        {"receive_id": "oc_1", "receive_id_type": "chat_id", "template": "red"},
    )

    bot2 = LarkBot(LarkConfig(webhook_url="https://example.test/hook"), transport=_ok_transport)
    rec = {}

    def fake_send_webhook_card(title, markdown, template="blue"):
        rec["call"] = (title, markdown, template)
        return {"route": "wh_card"}

    bot2.send_webhook_card = fake_send_webhook_card
    assert bot2.send("正文", card_title="标题", template="green") == {"route": "wh_card"}
    assert rec["call"] == ("标题", "正文", "green")


# ─────────────────────── 富文本 / 事件解析边界 ───────────────────────
def test_extract_post_text_edges():
    assert lk._extract_post_text("not a dict") == ""

    # 无 "content" 键时回退扫描支持的语言
    fallback = lk._extract_post_text({
        "fr_fr": {"title": "Bonjour", "content": [[{"tag": "text", "text": "salut"}]]},
        "de_de": {"title": "Hallo"},
    })
    assert fallback == "Bonjour\nsalut"

    body = {
        "title": "Hello @_user_1",
        "content": [
            "not-a-paragraph",
            [
                {"tag": "text", "text": "hi "},
                "junk",
                {"tag": "code_block", "text": "x=1"},
            ],
            [{"tag": "at", "user_name": "Bob"}],
        ],
    }
    out = lk._extract_post_text(body)
    assert [line.strip() for line in out.splitlines()] == ["Hello", "hi x=1", "@Bob"]
    assert "@_user_1" not in out


def test_extract_message_text_non_dict():
    assert lk.extract_message_text("not a message") == ""


def test_parse_lark_event_edges():
    assert lk.parse_lark_event({
        "header": {"event_type": "im.message.receive_v1"},
        "event": {"message": "oops"},
    }) is None
    assert lk.parse_lark_event({
        "event": {"type": "message", "message": []},
    }) is None


def test_extract_event_token_edges():
    assert lk.extract_event_token("not a dict") == ""
    assert lk.extract_event_token({"token": "root-token"}) == "root-token"
    assert lk.extract_event_token({"header": {"token": "hdr-token"}}) == "hdr-token"
    assert lk.extract_event_token({}) == ""
    assert lk.extract_event_token({"header": {}}) == ""


def test_inspect_event_payload_non_dict():
    d = lk.inspect_event_payload(["bad"], LarkConfig())
    assert d.status == 400 and d.body["msg"] == "请求体格式异常"


# ─────────────────────── 请求头 / 解密边界 ───────────────────────
def test_header_lookup_edges():
    class _NoGet:
        def __init__(self, items):
            self._items = items

        def items(self):
            return self._items

    assert lk._header(_NoGet([("x-lark-signature", "sig1")]), "X-Lark-Signature") == "sig1"
    assert lk._header({"x-lark-signature": "sig2"}, "X-Lark-Signature") == "sig2"
    assert lk._header({"X-Lark-Signature": "sig3"}, "x-lark-signature") == "sig3"
    assert lk._header(object(), "X-Lark-Signature") == ""


def _signed_headers(body: bytes, key: str):
    ts, nonce = "1700000000", "nonce-1"
    return {
        "X-Lark-Request-Timestamp": ts,
        "X-Lark-Request-Nonce": nonce,
        "X-Lark-Signature": compute_event_signature(ts, nonce, key, body),
    }


def test_decode_event_request_non_dict_json():
    payload, status, err = lk.decode_event_request(b"[1, 2]", {}, LarkConfig())
    assert payload is None and status == 400 and err == "请求体格式异常"


def test_aes_argument_validation():
    from alphalith import _aes

    with pytest.raises(ValueError, match="32 字节密钥"):
        _aes._expand_key_256(b"short")
    with pytest.raises(ValueError, match="32 字节密钥"):
        _aes.aes256_cbc_decrypt(b"", b"short", b"\x00" * 16)
    with pytest.raises(ValueError, match="IV 需要 16 字节"):
        _aes.aes256_cbc_decrypt(b"\x00" * 16, b"\x00" * 32, b"short")


def test_decode_event_request_decrypt_failures(monkeypatch):
    cfg = LarkConfig(encrypt_key=ENC_KEY)
    body = json.dumps({"encrypt": "not-a-valid-ciphertext"}).encode()
    payload, status, err = lk.decode_event_request(
        body, _signed_headers(body, cfg.encrypt_key), cfg
    )
    assert payload is None and status == 400 and "事件解密失败" in err

    body = json.dumps({"encrypt": "whatever"}).encode()
    headers = _signed_headers(body, cfg.encrypt_key)

    monkeypatch.setattr(lk, "decrypt_event", lambda enc, key: "not-json")
    payload, status, err = lk.decode_event_request(body, headers, cfg)
    assert payload is None and status == 400 and err == "解密后内容不是合法 JSON"

    monkeypatch.setattr(lk, "decrypt_event", lambda enc, key: "[1, 2]")
    payload, status, err = lk.decode_event_request(body, headers, cfg)
    assert payload is None and status == 400 and err == "解密后内容格式异常"


# ─────────────────────── 事件回调 HTTP 服务边界 ───────────────────────
def test_event_server_logging_health_404_and_duplicates():
    logs = []
    bot = _FakeBot()
    cfg = LarkConfig(host="127.0.0.1", port=0)
    server, _thread = lk.run_lark_event_server(
        cfg, bot=bot, handler=lambda t, c: "", async_dispatch=False, log_fn=logs.append,
    )
    host, port = server.server_address[:2]
    base = f"http://{host}:{port}"
    try:
        server.log("manual-log")
        assert "manual-log" in logs

        with urllib.request.urlopen(base + "/health", timeout=5) as r:
            health = json.loads(r.read().decode())
        assert health["status"] == "ok"
        assert any("GET /health" in line for line in logs)

        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen(base + "/nope", timeout=5)
        assert ei.value.code == 404
        assert json.loads(ei.value.read().decode())["code"] == 404

        # 回复为空时直接返回空串
        assert server.dispatch_message(
            LarkMessage(chat_id="oc_1", text="/x", sender_type="user")
        ) == ""
        assert bot.sent == []

        # 去重表超过上限：裁剪过期项后仍超限 → 保留最近 1024 条
        now = time.time()
        server._seen = {f"old-{i}": now for i in range(2050)}
        assert server.is_duplicate("") is False
        assert server.is_duplicate("brand-new") is False
        assert len(server._seen) == 1024
        assert "brand-new" in server._seen
        assert server.is_duplicate("brand-new") is True

        # 过期条目应被清理
        server._seen = {f"expired-{i}": now - 7200 for i in range(2050)}
        assert server.is_duplicate("fresh") is False
        assert len(server._seen) == 1
        assert "fresh" in server._seen
    finally:
        server.shutdown()
        server.server_close()


def test_event_server_raw_oversized_body_413():
    bot = _FakeBot()
    cfg = LarkConfig(host="127.0.0.1", port=0)
    server, _thread = lk.run_lark_event_server(cfg, bot=bot, async_dispatch=False)
    host, port = server.server_address[:2]
    try:
        raw = (
            "POST /lark/events HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Content-Type: application/json\r\n"
            f"Content-Length: {3 * 1024 * 1024}\r\n"
            "Connection: close\r\n\r\n"
        ).encode()
        status, body = _raw_http(host, port, raw)
        assert status == 413
        assert "请求体" in json.loads(body)["msg"]
        assert server.stats["errors"] >= 1
    finally:
        server.shutdown()
        server.server_close()


def test_event_handler_read_body_direct_errors():
    class _Handler:
        def __init__(self, headers):
            self.headers = headers
            self.rfile = io.BytesIO(b"")

    with pytest.raises(LarkError, match="Content-Length 非法"):
        lk.LarkEventHandler._read_body(_Handler({"Content-Length": "abc"}))
    with pytest.raises(LarkError, match="请求体过大或长度非法"):
        lk.LarkEventHandler._read_body(
            _Handler({"Content-Length": str(2 * 1024 * 1024 + 1)})
        )
    with pytest.raises(LarkError, match="请求体过大或长度非法"):
        lk.LarkEventHandler._read_body(_Handler({"Content-Length": "-1"}))

    h = _Handler({"Content-Length": "5"})
    h.rfile = io.BytesIO(b"hello")
    assert lk.LarkEventHandler._read_body(h) == b"hello"
