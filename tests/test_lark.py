"""v0.7 Lark / 飞书 Bot 离线测试：API 客户端 / Webhook / 加解密 / 事件解析 / 回调服务 / CLI。"""
import base64
import hashlib
import hmac
import json
import threading
import time
import urllib.error
import urllib.request

import pytest

import alphalith.lark as lk
import alphalith.telegram as tg
from alphalith.lark import (
    FEISHU_API_BASE,
    LARK_API_BASE,
    LARK_HELP_TEXT,
    LarkBot,
    LarkConfig,
    LarkError,
    LarkMessage,
    build_card,
    compute_event_signature,
    decode_event_request,
    decrypt_event,
    detect_receive_id_type,
    extract_message_text,
    handle_message,
    inspect_event_payload,
    parse_lark_event,
    run_lark_event_server,
    verify_event_signature,
)

ENC_KEY = "feishu-test-encrypt-key"
# 由 openssl enc -aes-256-cbc -K sha256(ENC_KEY) -iv key[:16] 生成
ENC_URL_VERIFY = (
    "uQELM6xn2lmgscwGlxI6ihieOua1gjSediRyAZPbTRIp+EjvjLgnLKoXvZb6PBcj9ip4YuYxU/"
    "Z04+f71USzqSVT7hpoZNb8jFrmJcAFKpE="
)
ENC_MESSAGE = (
    "ZVh2y1cMhFjA5j5pk5WQ6+lC2PqAdMhbbBf0EkY+q0B3GjMUubNiYH96k7JM4GB1GEMTnkoW/"
    "v8j8CxUTvN71ZeQex+6wRM1fm59E6fPeknu2+KfOk7kwhgvsrEB2D/QKEfNKXrVkewineKMEq"
    "ToxvGO7jbYVm3gDx0VW3uxFaOcdyCFlpw65UOIcAx2NgL7y3SXGO4+gLWPtBjSiCbmQvGCm5kZ5"
    "4imu6Xj02SlBAhrfIQCtzs627tyghbz7v1ZBkHk/G03mQCM/hyGPZ2tAVtW1vUqU4nAIIMIOaC"
    "GxDfeL+6qzfTLIK5+XgdxjP5bSB1eSv2YQYLwFOFCWdapg8eI/+dVfCkawHhpOCtOSdhRuLunr"
    "NRUOYhF7IjKJoE/7yjYBDLuihyj3UZBVakVxiyTG3n4CbAAedKL3lOTUfY="
)


# ─────────────────────── HTTP 假传输 ───────────────────────
class _FakeTransport:
    def __init__(self, responder=None):
        self.calls = []
        self.responder = responder or self._default

    @staticmethod
    def _default(url, payload, headers):
        if "/auth/v3/tenant_access_token/internal" in url:
            return {"code": 0, "msg": "ok", "tenant_access_token": "t-tenant-token", "expire": 7200}
        return {"code": 0, "msg": "success", "data": {"message_id": "om_sent_1"}}

    def __call__(self, url, payload, headers):
        self.calls.append((url, payload, dict(headers or {})))
        return self.responder(url, payload, headers)


# ─────────────────────── 配置与 ID 类型 ───────────────────────
def test_domain_base_urls():
    assert LarkConfig(domain="feishu").base_url() == FEISHU_API_BASE
    assert LarkConfig(domain="lark").base_url() == LARK_API_BASE
    assert LarkConfig(domain="lark", api_base="http://127.0.0.1:9/").base_url() == "http://127.0.0.1:9"
    assert LarkConfig(domain="unknown").base_url() == FEISHU_API_BASE


def test_detect_receive_id_type():
    assert detect_receive_id_type("oc_abc") == "chat_id"
    assert detect_receive_id_type("ou_abc") == "open_id"
    assert detect_receive_id_type("on_abc") == "union_id"
    assert detect_receive_id_type("a@b.com") == "email"
    assert detect_receive_id_type("oc_abc", "user_id") == "user_id"


def test_config_from_env(monkeypatch):
    for k in ("LARK_APP_ID", "FEISHU_APP_ID", "LARK_APP_SECRET", "FEISHU_APP_SECRET",
              "LARK_WEBHOOK_URL", "FEISHU_WEBHOOK_URL", "LARK_DOMAIN", "FEISHU_DOMAIN"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("FEISHU_APP_ID", "cli_1")
    monkeypatch.setenv("FEISHU_APP_SECRET", "sec")
    monkeypatch.setenv("FEISHU_WEBHOOK_URL", "https://open.feishu.cn/open-apis/bot/v2/hook/1")
    cfg = LarkConfig.from_env()
    assert cfg.app_id == "cli_1" and cfg.app_secret == "sec"
    assert cfg.domain == "feishu"
    assert cfg.webhook_url.endswith("/hook/1")
    monkeypatch.setenv("LARK_DOMAIN", "lark")
    assert LarkConfig.from_env().domain == "lark"
    assert LarkConfig.from_env(domain="feishu").domain == "feishu"


# ─────────────────────── 应用机器人 API ───────────────────────
def test_send_text_request_shape_and_token_cache():
    tr = _FakeTransport()
    bot = LarkBot(LarkConfig(app_id="cli_a", app_secret="s", receive_id="oc_chat_1"), transport=tr)
    out = bot.send_text("hello")
    assert out["message_id"] == "om_sent_1"

    # 第一次取 token，第二次发消息
    auth_url, auth_payload, _ = tr.calls[0]
    assert auth_url == f"{FEISHU_API_BASE}/auth/v3/tenant_access_token/internal"
    assert auth_payload == {"app_id": "cli_a", "app_secret": "s"}
    msg_url, msg_payload, msg_headers = tr.calls[1]
    assert msg_url == f"{FEISHU_API_BASE}/im/v1/messages?receive_id_type=chat_id"
    assert msg_headers["Authorization"] == "Bearer t-tenant-token"
    assert msg_payload["receive_id"] == "oc_chat_1"
    assert msg_payload["msg_type"] == "text"
    assert json.loads(msg_payload["content"]) == {"text": "hello"}

    # token 已缓存，再发一次只多一条消息请求
    bot.send_text("again", receive_id="ou_user", receive_id_type="open_id")
    assert len(tr.calls) == 3
    assert tr.calls[2][0].endswith("?receive_id_type=open_id")
    assert tr.calls[2][1]["receive_id"] == "ou_user"


def test_lark_domain_uses_larksuite():
    tr = _FakeTransport()
    bot = LarkBot(LarkConfig(app_id="a", app_secret="s", domain="lark", receive_id="oc_1"), transport=tr)
    bot.send_text("hi")
    assert tr.calls[0][0] == f"{LARK_API_BASE}/auth/v3/tenant_access_token/internal"
    assert tr.calls[1][0].startswith(f"{LARK_API_BASE}/im/v1/messages")


def test_send_card_shape():
    tr = _FakeTransport()
    bot = LarkBot(LarkConfig(app_id="a", app_secret="s", receive_id="oc_chat_1"), transport=tr)
    bot.send_card("标题", "**内容**", template="green")
    payload = tr.calls[-1][1]
    assert payload["msg_type"] == "interactive"
    card = json.loads(payload["content"])
    assert card["header"]["title"]["content"] == "标题"
    assert card["header"]["template"] == "green"
    assert card["elements"][0]["text"]["content"] == "**内容**"
    assert build_card("t", "m", footer="")["elements"][0]["tag"] == "div"
    assert "note" not in json.dumps(build_card("t", "m", footer=""), ensure_ascii=False)


def test_reply_text():
    tr = _FakeTransport()
    bot = LarkBot(LarkConfig(app_id="a", app_secret="s"), transport=tr)
    bot.reply_text("om_123", "pong")
    url, payload, headers = tr.calls[-1]
    assert url == f"{FEISHU_API_BASE}/im/v1/messages/om_123/reply"
    assert payload["msg_type"] == "text"
    assert json.loads(payload["content"]) == {"text": "pong"}
    assert headers["Authorization"].startswith("Bearer ")
    with pytest.raises(LarkError):
        bot.reply_text("", "x")


def test_send_truncates_long_text():
    tr = _FakeTransport()
    bot = LarkBot(LarkConfig(app_id="a", app_secret="s", receive_id="oc_1"), transport=tr)
    bot.send_text("x" * 5000)
    sent = json.loads(tr.calls[-1][1]["content"])["text"]
    assert len(sent) <= 4000 and sent.endswith("…")


def test_token_refreshes_on_invalid_token_code():
    tokens = {"n": 0}

    def responder(url, payload, headers):
        if "/auth/v3/tenant_access_token/internal" in url:
            tokens["n"] += 1
            return {"code": 0, "tenant_access_token": f"t-{tokens['n']}", "expire": 7200}
        if headers.get("Authorization") == "Bearer t-1":
            return {"code": 99991663, "msg": "Invalid access token"}
        return {"code": 0, "data": {"message_id": "om_ok"}}

    tr = _FakeTransport(responder)
    bot = LarkBot(LarkConfig(app_id="a", app_secret="s", receive_id="oc_1"), transport=tr)
    out = bot.send_text("hi")
    assert out["message_id"] == "om_ok"
    assert tokens["n"] == 2
    assert len(tr.calls) == 4  # auth, send(fail), auth(refresh), send(ok)


def test_api_error_and_token_error_raise():
    def responder(url, payload, headers):
        if "tenant_access_token" in url:
            return {"code": 10003, "msg": "invalid app_secret"}
        return {"code": 230001, "msg": "invalid receive_id"}

    tr = _FakeTransport(responder)
    bot = LarkBot(LarkConfig(app_id="a", app_secret="s", receive_id="oc_1"), transport=tr)
    with pytest.raises(LarkError) as ei:
        bot.send_text("hi")
    assert "10003" in str(ei.value) and "invalid app_secret" in str(ei.value)

    tr2 = _FakeTransport(lambda u, p, h: {"code": 230001, "msg": "invalid receive_id"})
    bot2 = LarkBot(LarkConfig(app_id="a", app_secret="s", receive_id="oc_1"), transport=tr2)
    with pytest.raises(LarkError) as ei2:
        bot2.send_text("hi")
    assert "230001" in str(ei2.value) and "invalid receive_id" in str(ei2.value)


def test_missing_credentials_and_receive_id():
    bot = LarkBot(LarkConfig(receive_id="oc_1"), transport=_FakeTransport())
    with pytest.raises(LarkError):
        bot.send_text("hi")
    bot2 = LarkBot(LarkConfig(app_id="a", app_secret="s"), transport=_FakeTransport())
    with pytest.raises(LarkError):
        bot2.send_text("hi")


# ─────────────────────── 自定义机器人 webhook ───────────────────────
def test_webhook_send_and_signature():
    tr = _FakeTransport(lambda u, p, h: {"code": 0, "msg": "success", "data": {}})
    cfg = LarkConfig(
        webhook_url="https://open.larksuite.com/open-apis/bot/v2/hook/abc",
        webhook_secret="my-secret",
    )
    bot = LarkBot(cfg, transport=tr)
    bot.send_webhook("alert!")
    url, payload, headers = tr.calls[0]
    assert url == cfg.webhook_url
    assert payload["msg_type"] == "text"
    assert payload["content"] == {"text": "alert!"}
    assert headers == {}  # 自定义机器人不带 Authorization
    ts, sign = payload["timestamp"], payload["sign"]
    expected = base64.b64encode(
        hmac.new(f"{ts}\nmy-secret".encode(), b"", hashlib.sha256).digest()
    ).decode()
    assert sign == expected


def test_webhook_card_and_legacy_status_code():
    tr = _FakeTransport(lambda u, p, h: {"StatusCode": 0, "StatusMessage": "success"})
    bot = LarkBot(LarkConfig(webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/x"), transport=tr)
    bot.send_webhook_card("标题", "内容")
    payload = tr.calls[0][1]
    assert payload["msg_type"] == "interactive"
    assert json.loads(json.dumps(payload["card"]))["header"]["title"]["content"] == "标题"
    assert "timestamp" not in payload


def test_webhook_error_raises():
    tr = _FakeTransport(lambda u, p, h: {"code": 19001, "msg": "param invalid"})
    bot = LarkBot(LarkConfig(webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/x"), transport=tr)
    with pytest.raises(LarkError) as ei:
        bot.send_webhook("hi")
    assert "19001" in str(ei.value) and "param invalid" in str(ei.value)
    with pytest.raises(LarkError):
        LarkBot(LarkConfig(), transport=tr).send_webhook("hi")


def test_send_routing():
    tr = _FakeTransport()
    # 有 app 凭证 + receive_id → 应用机器人
    bot = LarkBot(LarkConfig(app_id="a", app_secret="s", receive_id="oc_1",
                             webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/x"), transport=tr)
    bot.send("via app")
    assert "/im/v1/messages" in tr.calls[-1][0]
    # 仅 webhook → 自定义机器人
    tr2 = _FakeTransport(lambda u, p, h: {"code": 0})
    bot2 = LarkBot(LarkConfig(webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/x"), transport=tr2)
    bot2.send("via hook")
    assert tr2.calls[0][0].endswith("/hook/x")
    # app 凭证缺 receive_id
    with pytest.raises(LarkError) as ei:
        LarkBot(LarkConfig(app_id="a", app_secret="s"), transport=tr).send("x")
    assert "receive-id" in str(ei.value)
    # 什么都没有
    with pytest.raises(LarkError):
        LarkBot(LarkConfig(), transport=tr).send("x")


# ─────────────────────── 事件签名 / 解密 ───────────────────────
def test_verify_event_signature():
    body = b'{"encrypt":"abc"}'
    sig = compute_event_signature("1700000000", "nonce1", ENC_KEY, body)
    assert verify_event_signature("1700000000", "nonce1", ENC_KEY, body, sig)
    assert verify_event_signature("1700000000", "nonce1", ENC_KEY, body, sig.upper())
    assert not verify_event_signature("1700000001", "nonce1", ENC_KEY, body, sig)
    assert not verify_event_signature("", "nonce1", ENC_KEY, body, sig)
    assert not verify_event_signature("1", "n", ENC_KEY, body, "")
    # 与直接 formula 对比
    assert sig == hashlib.sha256(f"1700000000nonce1{ENC_KEY}{body.decode()}".encode()).hexdigest()


def test_decrypt_event_openssl_fixture():
    plain = decrypt_event(ENC_URL_VERIFY, ENC_KEY)
    data = json.loads(plain)
    assert data == {"challenge": "chal-123", "token": "vtoken-abc", "type": "url_verification"}

    msg = json.loads(decrypt_event(ENC_MESSAGE, ENC_KEY))
    assert msg["header"]["event_type"] == "im.message.receive_v1"
    assert msg["event"]["message"]["chat_id"] == "oc_chat1"


def test_decrypt_event_wrong_key_and_bad_input():
    with pytest.raises(LarkError):
        decrypt_event(ENC_URL_VERIFY, "wrong-key")
    with pytest.raises(LarkError):
        decrypt_event("not-base64!!!", ENC_KEY)
    with pytest.raises(LarkError):
        decrypt_event(base64.b64encode(b"short").decode(), ENC_KEY)
    with pytest.raises(LarkError):
        decrypt_event(ENC_URL_VERIFY, "")


# ─────────────────────── 事件解析 ───────────────────────
def _v2_message_event(text="/help", chat_id="oc_chat1", message_id="om_1", sender_type="user"):
    return {
        "schema": "2.0",
        "header": {
            "event_id": "ev_1", "token": "vtoken", "event_type": "im.message.receive_v1",
        },
        "event": {
            "sender": {
                "sender_id": {"open_id": "ou_user1", "user_id": "u1"},
                "sender_type": sender_type,
            },
            "message": {
                "message_id": message_id, "chat_id": chat_id, "chat_type": "p2p",
                "message_type": "text",
                "content": json.dumps({"text": text}, ensure_ascii=False),
            },
        },
    }


def test_parse_lark_event_v2():
    msg = parse_lark_event(_v2_message_event("@_user_1 /analyze 600519 quick"))
    assert msg is not None
    assert msg.event_id == "ev_1" and msg.message_id == "om_1"
    assert msg.chat_id == "oc_chat1" and msg.chat_type == "p2p"
    assert msg.sender_open_id == "ou_user1" and msg.sender_type == "user"
    assert msg.text == "/analyze 600519 quick"
    assert "message_id" in msg.to_dict()


def test_parse_lark_event_v1_and_non_message():
    v1 = {
        "uuid": "ev-uuid-1", "token": "vtoken", "type": "event_callback",
        "event": {
            "type": "message",
            "sender": {"sender_id": {"open_id": "ou_1"}, "sender_type": "user"},
            "message": {
                "message_id": "om_v1", "chat_id": "oc_v1", "chat_type": "group",
                "message_type": "text", "content": json.dumps({"text": "/help"}),
            },
        },
    }
    msg = parse_lark_event(v1)
    assert msg is not None and msg.event_id == "ev-uuid-1" and msg.message_id == "om_v1"
    assert msg.text == "/help"

    other = {"schema": "2.0", "header": {"event_type": "im.chat.member.user.added_v1"}, "event": {}}
    assert parse_lark_event(other) is None
    assert parse_lark_event({}) is None
    assert parse_lark_event("nope") is None


def test_extract_message_text():
    msg = {"message_type": "text", "content": json.dumps({"text": "@_user_1  /compare 600519 NVDA "})}
    assert extract_message_text(msg) == "/compare 600519 NVDA"
    assert extract_message_text({"message_type": "text", "content": "raw /help"}) == "raw /help"
    assert extract_message_text({"message_type": "image", "content": "{}"}) == ""
    post = {
        "message_type": "post",
        "content": json.dumps({
            "zh_cn": {
                "title": "标题",
                "content": [
                    [{"tag": "text", "text": "第一段 "}, {"tag": "at", "user_name": "Bot"}],
                    [{"tag": "a", "text": "/help"}],
                ],
            }
        }),
    }
    assert extract_message_text(post) == "标题\n第一段 @Bot\n/help"
    assert extract_message_text({"message_type": "post", "content": "not json"}) == ""


def test_inspect_url_verification():
    cfg = LarkConfig(verification_token="vtoken")
    d = inspect_event_payload(
        {"challenge": "abc", "token": "vtoken", "type": "url_verification"}, cfg
    )
    assert d.status == 200 and d.challenge and d.body == {"challenge": "abc"}
    bad = inspect_event_payload(
        {"challenge": "abc", "token": "other", "type": "url_verification"}, cfg
    )
    assert bad.status == 403 and not bad.challenge


def test_inspect_event_token_and_message():
    cfg = LarkConfig(verification_token="vtoken")
    d = inspect_event_payload(_v2_message_event("/help"), cfg)
    assert d.status == 200 and d.message is not None and d.message.text == "/help"
    wrong = _v2_message_event("/help")
    wrong["header"]["token"] = "bad"
    d2 = inspect_event_payload(wrong, LarkConfig(verification_token="vtoken"))
    assert d2.status == 401 and d2.message is None
    # 未配置 token 时不校验
    d3 = inspect_event_payload(wrong, LarkConfig())
    assert d3.status == 200
    # 非消息事件 → 200 ignored
    d4 = inspect_event_payload(
        {"schema": "2.0", "header": {"event_type": "im.chat.member.user.added_v1", "token": "x"}, "event": {}},
        LarkConfig(),
    )
    assert d4.status == 200 and d4.body["msg"] == "ignored"


def test_decode_event_request_plain_and_encrypted():
    cfg = LarkConfig(verification_token="vtoken-abc")
    body = json.dumps({"challenge": "chal-123", "token": "vtoken-abc", "type": "url_verification"}).encode()
    payload, status, err = decode_event_request(body, {}, cfg)
    assert status == 200 and err == "" and payload["challenge"] == "chal-123"

    # 加密 + 签名
    enc_cfg = LarkConfig(verification_token="vtoken-abc", encrypt_key=ENC_KEY)
    enc_body = json.dumps({"encrypt": ENC_URL_VERIFY}).encode()
    ts, nonce = "1700000000", "nonce-x"
    sig = compute_event_signature(ts, nonce, ENC_KEY, enc_body)
    headers = {
        "X-Lark-Request-Timestamp": ts,
        "X-Lark-Request-Nonce": nonce,
        "X-Lark-Signature": sig,
    }
    payload, status, err = decode_event_request(enc_body, headers, enc_cfg)
    assert status == 200 and payload["challenge"] == "chal-123"

    # 签名错误 / 缺签名头
    bad_headers = dict(headers, **{"X-Lark-Signature": "deadbeef"})
    _, status, err = decode_event_request(enc_body, bad_headers, enc_cfg)
    assert status == 403 and "签名" in err
    _, status, err = decode_event_request(enc_body, {}, enc_cfg)
    assert status == 403 and "签名头" in err

    # 加密事件但未配置 encrypt_key
    _, status, err = decode_event_request(enc_body, {}, cfg)
    assert status == 400 and "encrypt_key" in err

    # 空体 / 非法 JSON
    assert decode_event_request(b"", {}, cfg)[1] == 400
    assert decode_event_request(b"not json", {}, cfg)[1] == 400


def test_decrypt_message_fixture_event():
    plain = json.loads(decrypt_event(ENC_MESSAGE, ENC_KEY))
    msg = parse_lark_event(plain)
    assert msg is not None
    assert msg.chat_id == "oc_chat1"
    assert msg.text == "/help"
    d = inspect_event_payload(plain, LarkConfig(verification_token="vtoken-abc"))
    assert d.status == 200 and d.message is not None


# ─────────────────────── 指令 ───────────────────────
def test_handle_message_help_and_commands(monkeypatch):
    assert handle_message("/help") == LARK_HELP_TEXT
    assert handle_message("/start") == LARK_HELP_TEXT
    assert "oc_123" in handle_message("/id", chat_id="oc_123")
    assert "未知指令" in handle_message("/foo")
    assert "/help" in handle_message("你好")

    called = {}

    def fake_analyze(symbol, depth="standard", persist=True):
        called.update(symbol=symbol, depth=depth, persist=persist)
        from alphalith.market import Market
        from alphalith.schema import Decision

        return Decision(
            symbol="600519.SS", market=Market.A_STOCK, currency="CNY",
            action="buy", confidence=0.7, entry_price=1500.0,
            stop_loss=1455.0, take_profit=1590.0, reasoning="ok",
        )

    monkeypatch.setattr(tg, "analyze", fake_analyze)
    reply = handle_message("/analyze 600519 quick")
    assert called == {"symbol": "600519", "depth": "quick", "persist": False}
    assert "600519.SS" in reply


# ─────────────────────── 事件回调服务 ───────────────────────
class _FakeLarkBot:
    def __init__(self, fail=False):
        self.sent = []
        self.fail = fail

    def send_text(self, text, receive_id=None, receive_id_type=None):
        if self.fail:
            raise LarkError("send boom")
        self.sent.append(("text", receive_id, text))
        return {"message_id": "om_reply"}

    def send_card(self, title, markdown, receive_id=None, receive_id_type=None, template="blue"):
        self.sent.append(("card", receive_id, f"{title}|{markdown}"))
        return {"message_id": "om_card"}


def _http_post(url, payload, headers=None, raw=None):
    body = raw if raw is not None else json.dumps(payload).encode()
    req = urllib.request.Request(
        url, data=body,
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.loads(r.read().decode())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode())


def _http_get(url):
    with urllib.request.urlopen(url, timeout=5) as r:
        return r.status, json.loads(r.read().decode())


def test_event_server_http_flow():
    fake_bot = _FakeLarkBot()
    cfg = LarkConfig(host="127.0.0.1", port=0, verification_token="vtoken")
    server, _thread = run_lark_event_server(
        cfg, bot=fake_bot, handler=lambda text, chat_id: f"echo[{chat_id}]:{text}",
        async_dispatch=False,
    )
    host, port = server.server_address[:2]
    base = f"http://{host}:{port}"
    try:
        # URL 校验
        code, body = _http_post(
            base + "/lark/events",
            {"challenge": "chal-xyz", "token": "vtoken", "type": "url_verification"},
        )
        assert code == 200 and body == {"challenge": "chal-xyz"}

        # 消息事件
        ev = _v2_message_event("@_user_1 /help", chat_id="oc_chat1", message_id="om_1")
        code, body = _http_post(base + "/feishu/events", ev)
        assert code == 200 and body["msg"] == "ok" and body["replied"] is True
        assert fake_bot.sent == [("text", "oc_chat1", "echo[oc_chat1]:/help")]

        # 重复投递 → 去重
        code, body = _http_post(base + "/lark/events", ev)
        assert code == 200 and body["msg"] == "duplicate"
        assert len(fake_bot.sent) == 1

        # token 不匹配 → 401
        bad = _v2_message_event("/help", message_id="om_2")
        bad["header"]["token"] = "wrong"
        code, body = _http_post(base + "/lark/events", bad)
        assert code == 401
        assert len(fake_bot.sent) == 1

        # 非消息事件 → ignored
        other = {"schema": "2.0", "header": {"event_type": "im.chat.updated", "token": "vtoken"}, "event": {}}
        code, body = _http_post(base + "/lark/events", other)
        assert code == 200 and body["msg"] == "ignored"

        # 未知路径 → 404
        code, _body = _http_post(base + "/nope", {})
        assert code == 404

        # 健康检查
        code, health = _http_get(base + "/health")
        assert code == 200 and health["status"] == "ok"
        assert health["domain"] == "feishu" and health["stats"]["replied"] == 1
        assert health["stats"]["duplicates"] == 1
    finally:
        server.shutdown()
        server.server_close()


def test_event_server_async_dispatch_and_card():
    fake_bot = _FakeLarkBot()

    def handler(text, chat_id):
        assert text == "/help"
        return "async-reply"

    cfg = LarkConfig(host="127.0.0.1", port=0, use_card=True)
    server, _thread = run_lark_event_server(
        cfg, bot=fake_bot, handler=handler, async_dispatch=True,
    )
    host, port = server.server_address[:2]
    try:
        ev = _v2_message_event("/help", chat_id="oc_chat_async", message_id="om_async")
        code, body = _http_post(f"http://{host}:{port}/lark/events", ev)
        assert code == 200 and body["msg"] == "accepted"
        deadline = time.time() + 3
        while time.time() < deadline and not fake_bot.sent:
            time.sleep(0.02)
        assert fake_bot.sent and fake_bot.sent[0][0] == "card"
        assert fake_bot.sent[0][1] == "oc_chat_async"
        assert "async-reply" in fake_bot.sent[0][2]
    finally:
        server.shutdown()
        server.server_close()


def test_event_server_encrypted_http_flow():
    fake_bot = _FakeLarkBot()
    cfg = LarkConfig(host="127.0.0.1", port=0, encrypt_key=ENC_KEY, verification_token="vtoken-abc")
    server, _thread = run_lark_event_server(
        cfg, bot=fake_bot, handler=lambda t, c: "enc-reply: " + t, async_dispatch=False,
    )
    host, port = server.server_address[:2]
    try:
        body = json.dumps({"encrypt": ENC_URL_VERIFY}).encode()
        ts, nonce = str(int(time.time())), "nonce-http"
        sig = compute_event_signature(ts, nonce, ENC_KEY, body)
        code, resp = _http_post(
            f"http://{host}:{port}/lark/events", None, raw=body,
            headers={
                "X-Lark-Request-Timestamp": ts,
                "X-Lark-Request-Nonce": nonce,
                "X-Lark-Signature": sig,
            },
        )
        assert code == 200 and resp["challenge"] == "chal-123"

        msg_body = json.dumps({"encrypt": ENC_MESSAGE}).encode()
        sig2 = compute_event_signature(ts, nonce, ENC_KEY, msg_body)
        code, resp = _http_post(
            f"http://{host}:{port}/lark/events", None, raw=msg_body,
            headers={
                "X-Lark-Request-Timestamp": ts,
                "X-Lark-Request-Nonce": nonce,
                "X-Lark-Signature": sig2,
            },
        )
        assert code == 200 and resp["replied"] is True
        assert fake_bot.sent[-1][1] == "oc_chat1"
        assert "enc-reply" in fake_bot.sent[-1][2]

        # 错签名
        code, _ = _http_post(
            f"http://{host}:{port}/lark/events", None, raw=body,
            headers={
                "X-Lark-Request-Timestamp": ts,
                "X-Lark-Request-Nonce": nonce,
                "X-Lark-Signature": "bad",
            },
        )
        assert code == 403
    finally:
        server.shutdown()
        server.server_close()


def test_dispatch_message_filters_and_errors():
    fake_bot = _FakeLarkBot()
    cfg = LarkConfig()
    server, _thread = run_lark_event_server(
        cfg, bot=fake_bot, handler=lambda t, c: "reply", async_dispatch=False,
    )
    try:
        # 机器人自己发的消息不处理
        bot_msg = LarkMessage(message_id="om_b", chat_id="oc_1", sender_type="app", text="/help")
        assert server.dispatch_message(bot_msg) == ""
        # 空文本不处理
        empty = LarkMessage(message_id="om_e", chat_id="oc_1", text="")
        assert server.dispatch_message(empty) == ""
        assert fake_bot.sent == []

        # handler 抛异常 → 回复错误信息
        def boom(t, c):
            raise RuntimeError("handler boom")

        server.handler = boom
        r = server.dispatch_message(LarkMessage(message_id="om_x", chat_id="oc_1", text="/help"))
        assert "处理异常" in r and "handler boom" in r
        assert "处理异常" in fake_bot.sent[-1][2]

        # 发送失败 → 记录错误，不崩溃
        fail_bot = _FakeLarkBot(fail=True)
        server.bot = fail_bot
        server.handler = lambda t, c: "reply"
        server.dispatch_message(LarkMessage(message_id="om_y", chat_id="oc_1", text="/help"))
        assert server.stats["errors"] >= 1
        assert "send boom" in server.stats["last_error"]

        # 去重工具
        assert server.is_duplicate("k1") is False
        assert server.is_duplicate("k1") is True
        assert server.is_duplicate("") is False
    finally:
        server.shutdown()
        server.server_close()


# ─────────────────────── CLI ───────────────────────
def _clear_lark_env(monkeypatch):
    for k in ("LARK_DOMAIN", "FEISHU_DOMAIN", "LARK_APP_ID", "FEISHU_APP_ID",
              "LARK_APP_SECRET", "FEISHU_APP_SECRET", "LARK_RECEIVE_ID", "FEISHU_RECEIVE_ID",
              "LARK_RECEIVE_ID_TYPE", "FEISHU_RECEIVE_ID_TYPE",
              "LARK_WEBHOOK_URL", "FEISHU_WEBHOOK_URL",
              "LARK_WEBHOOK_SECRET", "FEISHU_WEBHOOK_SECRET",
              "LARK_VERIFICATION_TOKEN", "FEISHU_VERIFICATION_TOKEN",
              "LARK_ENCRYPT_KEY", "FEISHU_ENCRYPT_KEY"):
        monkeypatch.delenv(k, raising=False)


def test_cli_requires_credentials(monkeypatch, capsys):
    from alphalith.cli import main

    _clear_lark_env(monkeypatch)
    rc = main(["feishu"])
    assert rc == 2
    out = capsys.readouterr().out
    assert "缺少 Lark/飞书应用凭证" in out


def test_cli_webhook_only_guidance(monkeypatch, capsys):
    from alphalith.cli import main

    _clear_lark_env(monkeypatch)
    rc = main(["lark", "--webhook-url", "https://open.larksuite.com/open-apis/bot/v2/hook/x"])
    assert rc == 2
    out = capsys.readouterr().out
    assert "仅配置了自定义机器人 webhook" in out


def test_cli_test_success_with_webhook(monkeypatch, capsys):
    from alphalith.cli import main

    _clear_lark_env(monkeypatch)
    sent = []
    monkeypatch.setattr(lk.LarkBot, "send", lambda self, text, **k: sent.append(text) or {})
    rc = main(["lark", "--webhook-url", "https://open.larksuite.com/open-apis/bot/v2/hook/x", "--test"])
    assert rc == 0
    assert sent and "已连接" in sent[0]
    out = capsys.readouterr().out
    assert "测试消息已发送" in out and "Lark" in out


def test_cli_test_feishu_with_app_credentials(monkeypatch, capsys):
    from alphalith.cli import main

    _clear_lark_env(monkeypatch)
    sent = []
    monkeypatch.setattr(lk.LarkBot, "send", lambda self, text, **k: sent.append(text) or {})
    rc = main(["feishu", "--app-id", "cli_1", "--app-secret", "sec",
               "--receive-id", "oc_chat_1", "--test"])
    assert rc == 0
    assert sent
    assert "飞书" in capsys.readouterr().out


def test_cli_test_failure(monkeypatch, capsys):
    from alphalith.cli import main

    _clear_lark_env(monkeypatch)

    def boom(self, text, **k):
        raise LarkError("invalid app credentials")

    monkeypatch.setattr(lk.LarkBot, "send", boom)
    rc = main(["lark", "--webhook-url", "https://open.larksuite.com/open-apis/bot/v2/hook/x", "--test"])
    assert rc == 1
    assert "invalid app credentials" in capsys.readouterr().out


def test_cli_message_push(monkeypatch, capsys):
    from alphalith.cli import main

    _clear_lark_env(monkeypatch)
    sent = []
    monkeypatch.setattr(lk.LarkBot, "send", lambda self, text, **k: sent.append(text) or {})
    rc = main(["feishu", "--webhook-url", "https://open.feishu.cn/open-apis/bot/v2/hook/x",
               "--message", "hello lark"])
    assert rc == 0 and sent == ["hello lark"]
    assert "消息已发送" in capsys.readouterr().out


def test_cli_default_domain_lark_vs_feishu(monkeypatch):
    from alphalith.cli import main

    _clear_lark_env(monkeypatch)
    captured = {}

    # 让 run_lark_event_server 抛异常提前退出阻塞循环，检查传入配置
    def fake_run_raise(cfg, **kwargs):
        captured["cfg"] = cfg
        raise RuntimeError("stop-after-config")

    monkeypatch.setattr(lk, "run_lark_event_server", fake_run_raise)
    for cmd, expected in (("lark", "lark"), ("feishu", "feishu")):
        with pytest.raises(RuntimeError):
            main([cmd, "--app-id", "a", "--app-secret", "s"])
        assert captured["cfg"].domain == expected

    # --domain 显式覆盖
    with pytest.raises(RuntimeError):
        main(["feishu", "--domain", "lark", "--app-id", "a", "--app-secret", "s"])
    assert captured["cfg"].domain == "lark"


# ─────────────────────── 与 TradingView Webhook 集成 ───────────────────────
def test_webhook_build_notifier_includes_lark(monkeypatch):
    from alphalith.webhook import WebhookConfig, _build_notifier

    sent = []
    monkeypatch.setattr(lk.LarkBot, "send", lambda self, text, **k: sent.append(text) or {})
    cfg = WebhookConfig(lark_webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/x")
    fn = _build_notifier(cfg)
    assert fn is not None
    fn("TradingView alert")
    assert sent == ["TradingView alert"]


def test_webhook_build_notifier_combines_channels(monkeypatch):
    from alphalith.webhook import WebhookConfig, _build_notifier

    calls = []
    monkeypatch.setattr(
        tg.TelegramBot, "send_message",
        lambda self, text, chat_id=None, **k: calls.append(("tg", chat_id, text)) or {},
    )
    monkeypatch.setattr(
        lk.LarkBot, "send",
        lambda self, text, **k: calls.append(("lark", text)) or {},
    )
    cfg = WebhookConfig(
        telegram_token="T", telegram_chat_id="123",
        lark_webhook_url="https://open.larksuite.com/open-apis/bot/v2/hook/x",
        lark_domain="lark",
    )
    fn = _build_notifier(cfg)
    fn("alert")
    assert calls == [("tg", "123", "alert"), ("lark", "alert")]


def test_webhook_notifier_partial_failure_still_delivers(monkeypatch):
    from alphalith.webhook import WebhookConfig, _build_notifier

    delivered = []

    def tg_fail(self, text, chat_id=None, **k):
        raise RuntimeError("telegram down")

    monkeypatch.setattr(tg.TelegramBot, "send_message", tg_fail)
    monkeypatch.setattr(lk.LarkBot, "send", lambda self, text, **k: delivered.append(text) or {})
    cfg = WebhookConfig(
        telegram_token="T", telegram_chat_id="123",
        lark_webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/x",
    )
    fn = _build_notifier(cfg)
    fn("alert")
    assert delivered == ["alert"]

    # 两个渠道都失败才抛错
    def lark_fail(self, text, **k):
        raise RuntimeError("lark down")

    monkeypatch.setattr(lk.LarkBot, "send", lark_fail)
    fn2 = _build_notifier(cfg)
    with pytest.raises(RuntimeError) as ei:
        fn2("alert")
    assert "telegram down" in str(ei.value) and "lark down" in str(ei.value)
