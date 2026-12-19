"""
Lark / 飞书 Bot — v0.7 零依赖（stdlib urllib + http.server）双向通道。

同一套代码同时支持两个区域域名：
  feishu → https://open.feishu.cn/open-apis        飞书（中国）
  lark   → https://open.larksuite.com/open-apis    Lark（国际版）

三种接入方式：
  1. 应用机器人推送：app_id + app_secret → tenant_access_token → im/v1/messages
  2. 自定义机器人推送：webhook_url（群机器人，支持签名密钥）
  3. 事件订阅接收指令：HTTP 回调服务（POST /lark/events 或 /feishu/events）
     · url_verification challenge 握手
     · verification_token 校验
     · X-Lark-Signature 签名校验 + AES-256-CBC 事件解密（纯 Python 实现）
     · im.message.receive_v1 → /analyze /compare /backtest /id /help

启动：
  alphalith feishu --app-id $FEISHU_APP_ID --app-secret $FEISHU_APP_SECRET --port 8788
  alphalith lark   --app-id $LARK_APP_ID --app-secret $LARK_APP_SECRET --port 8788
  alphalith lark   --webhook-url https://open.larksuite.com/open-apis/bot/v2/hook/xxx --test
  alphalith feishu --app-id ... --app-secret ... --receive-id oc_xxx --test
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Callable, Mapping, Optional

from ._aes import decrypt_event_payload

FEISHU_API_BASE = "https://open.feishu.cn/open-apis"
LARK_API_BASE = "https://open.larksuite.com/open-apis"
DOMAINS: dict[str, str] = {
    "feishu": FEISHU_API_BASE,
    "lark": LARK_API_BASE,
}
DOMAIN_LABELS: dict[str, str] = {
    "feishu": "飞书（中国）",
    "lark": "Lark（国际版）",
}

MAX_MESSAGE_LEN = 4000
DEFAULT_EVENT_PORT = 8788
DEPTHS = ("quick", "standard", "deep")

EVENT_PATHS = {
    "/lark/events",
    "/lark/event",
    "/feishu/events",
    "/feishu/event",
    "/events",
    "/webhook/lark",
    "/webhook/feishu",
}

_TOKEN_INVALID_CODES = {99991661, 99991663, 99991664}

LARK_HELP_TEXT = """🪨 Alphalith · 慧投 Bot 指令（Lark / 飞书）

/analyze <标的> [quick|standard|deep]
    7 层 13 节点投研委员会分析
    例：/analyze 600519 quick
/compare <标的1> <标的2> ...
    跨市场横向对比（A股/港股/美股）
    例：/compare 600519 0700.HK NVDA
/backtest <标的> [策略]
    策略回测（ma_cross/macd/rsi/bollinger/momentum/reversal/llm）
    例：/backtest 600519 rsi
/id    查看当前 chat id
/help  显示本帮助"""


class LarkError(RuntimeError):
    """Lark / 飞书 API 调用或事件处理失败。"""


Transport = Callable[[str, Optional[dict[str, Any]], dict[str, str]], dict[str, Any]]


# ─────────────────────────── 配置 ───────────────────────────
@dataclass
class LarkConfig:
    app_id: str = ""
    app_secret: str = ""
    domain: str = "feishu"           # feishu | lark
    api_base: str = ""               # 显式覆盖域名
    receive_id: str = ""             # 默认推送目标（chat_id / open_id / user_id / email）
    receive_id_type: str = ""        # 留空按 receive_id 前缀自动判断
    verification_token: str = ""
    encrypt_key: str = ""
    webhook_url: str = ""            # 自定义机器人 webhook 地址
    webhook_secret: str = ""         # 自定义机器人签名密钥
    host: str = "127.0.0.1"
    port: int = DEFAULT_EVENT_PORT
    timeout: int = 20
    use_card: bool = False           # 指令回复使用交互卡片

    @classmethod
    def from_env(cls, domain: Optional[str] = None) -> "LarkConfig":
        def env(*names: str, default: str = "") -> str:
            for n in names:
                v = os.getenv(n)
                if v:
                    return v
            return default

        return cls(
            app_id=env("LARK_APP_ID", "FEISHU_APP_ID"),
            app_secret=env("LARK_APP_SECRET", "FEISHU_APP_SECRET"),
            domain=domain or env("LARK_DOMAIN", "FEISHU_DOMAIN", default="feishu"),
            receive_id=env("LARK_RECEIVE_ID", "FEISHU_RECEIVE_ID"),
            receive_id_type=env("LARK_RECEIVE_ID_TYPE", "FEISHU_RECEIVE_ID_TYPE"),
            verification_token=env("LARK_VERIFICATION_TOKEN", "FEISHU_VERIFICATION_TOKEN"),
            encrypt_key=env("LARK_ENCRYPT_KEY", "FEISHU_ENCRYPT_KEY"),
            webhook_url=env("LARK_WEBHOOK_URL", "FEISHU_WEBHOOK_URL"),
            webhook_secret=env("LARK_WEBHOOK_SECRET", "FEISHU_WEBHOOK_SECRET"),
            use_card=env("LARK_USE_CARD", "FEISHU_USE_CARD", default="").lower()
            in ("1", "true", "yes", "on"),
        )

    def base_url(self) -> str:
        if self.api_base:
            return self.api_base.rstrip("/")
        return DOMAINS.get((self.domain or "feishu").lower(), FEISHU_API_BASE)


def detect_receive_id_type(receive_id: str, explicit: str = "") -> str:
    """按 ID 前缀推断 receive_id_type（oc_ / ou_ / on_ / 邮箱），可被显式值覆盖。"""
    if explicit:
        return explicit
    rid = (receive_id or "").strip()
    if rid.startswith("oc_"):
        return "chat_id"
    if rid.startswith("ou_"):
        return "open_id"
    if rid.startswith("on_"):
        return "union_id"
    if "@" in rid:
        return "email"
    return "chat_id"


# ─────────────────────────── HTTP 传输 ───────────────────────────
def _post_json(
    url: str,
    payload: Optional[dict[str, Any]],
    headers: dict[str, str],
    timeout: int = 20,
) -> dict[str, Any]:
    """默认传输：POST JSON（stdlib urllib）。HTTP 错误体若为 JSON 也解析返回。"""
    body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json; charset=utf-8", **(headers or {})},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", errors="replace")
        try:
            data = json.loads(text)
            if isinstance(data, dict):
                return data
        except (ValueError, TypeError):
            pass
        raise LarkError(f"HTTP {e.code}: {text[:200]}") from e
    except (urllib.error.URLError, OSError) as e:
        raise LarkError(f"网络错误: {e}") from e
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as e:
        raise LarkError(f"响应不是合法 JSON: {text[:200]}") from e
    if not isinstance(data, dict):
        raise LarkError("Lark / 飞书响应格式异常")
    return data


# ─────────────────────────── 卡片与截断 ───────────────────────────
def _truncate(text: str, limit: int = MAX_MESSAGE_LEN) -> str:
    msg = (text or "").strip() or "（空消息）"
    if len(msg) > limit:
        msg = msg[: limit - 1] + "…"
    return msg


def build_card(
    title: str,
    markdown: str,
    template: str = "blue",
    footer: str = "Alphalith · 慧投 · Sealed in the Bedrock",
) -> dict[str, Any]:
    """构造飞书消息卡片（interactive）。"""
    card: dict[str, Any] = {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": _truncate(title, 200)},
            "template": template,
        },
        "elements": [
            {
                "tag": "div",
                "text": {"tag": "lark_md", "content": _truncate(markdown)},
            },
        ],
    }
    if footer:
        card["elements"].append({
            "tag": "note",
            "elements": [{"tag": "plain_text", "content": footer}],
        })
    return card


# ─────────────────────────── Bot 客户端 ───────────────────────────
class LarkBot:
    """Lark / 飞书机器人最小客户端（可注入 transport 用于离线测试）。

    支持：
      · 应用机器人：tenant_access_token（自动缓存/提前刷新/失效重试）→ im/v1/messages
      · 自定义机器人：webhook_url（+ 可选 webhook_secret 签名）
    """

    def __init__(self, config: LarkConfig, transport: Optional[Transport] = None):
        self.config = config
        if transport is None:
            transport = lambda url, payload, headers: _post_json(  # noqa: E731
                url, payload, headers, timeout=config.timeout
            )
        self._transport = transport
        self._token = ""
        self._token_expires_at = 0.0
        self._lock = threading.Lock()

    # ---------- tenant_access_token ----------
    def get_tenant_access_token(self, force: bool = False) -> str:
        if not (self.config.app_id and self.config.app_secret):
            raise LarkError("缺少 app_id / app_secret")
        now = time.time()
        with self._lock:
            if not force and self._token and now < self._token_expires_at:
                return self._token
            url = f"{self.config.base_url()}/auth/v3/tenant_access_token/internal"
            data = self._transport(
                url,
                {"app_id": self.config.app_id, "app_secret": self.config.app_secret},
                {},
            )
            if not isinstance(data, dict):
                raise LarkError("获取 tenant_access_token 响应异常")
            code = data.get("code", 0)
            if code != 0:
                raise LarkError(
                    f"获取 tenant_access_token 失败 {code}: {data.get('msg', '未知错误')}"
                )
            token = str(data.get("tenant_access_token") or "")
            if not token:
                raise LarkError("响应缺少 tenant_access_token")
            expire = int(data.get("expire") or 7200)
            margin = 300 if expire > 600 else max(1, expire // 2)
            self._token = token
            self._token_expires_at = now + max(1, expire - margin)
            return token

    def _api_call(
        self,
        path: str,
        payload: Optional[dict[str, Any]] = None,
        *,
        auth: bool = True,
        retry_token: bool = True,
    ) -> dict[str, Any]:
        url = f"{self.config.base_url()}{path}"
        headers = {"Content-Type": "application/json; charset=utf-8"}
        if auth:
            headers["Authorization"] = f"Bearer {self.get_tenant_access_token()}"
        data = self._transport(url, payload or {}, headers)
        if not isinstance(data, dict):
            raise LarkError("Lark / 飞书 API 响应格式异常")
        code = data.get("code", 0)
        if code in _TOKEN_INVALID_CODES and auth and retry_token:
            # token 被提前失效：强制刷新后重试一次
            self.get_tenant_access_token(force=True)
            return self._api_call(path, payload, auth=auth, retry_token=False)
        if code != 0:
            raise LarkError(f"Lark / 飞书 API 错误 {code}: {data.get('msg', '未知错误')}")
        result = data.get("data")
        return result if isinstance(result, dict) else {}

    def _messages_path(self, receive_id: str, explicit_type: str = "") -> str:
        rtype = detect_receive_id_type(
            receive_id, str(explicit_type or self.config.receive_id_type or "")
        )
        return f"/im/v1/messages?receive_id_type={urllib.parse.quote(rtype)}"

    def send_text(
        self,
        text: str,
        receive_id: Optional[str] = None,
        receive_id_type: Optional[str] = None,
    ) -> dict[str, Any]:
        rid = str(receive_id or self.config.receive_id or "").strip()
        if not rid:
            raise LarkError("缺少接收方 receive_id（chat_id / open_id / user_id / email）")
        msg = _truncate(text)
        payload = {
            "receive_id": rid,
            "msg_type": "text",
            "content": json.dumps({"text": msg}, ensure_ascii=False),
        }
        return self._api_call(
            self._messages_path(rid, receive_id_type or ""), payload
        )

    def send_card(
        self,
        title: str,
        markdown: str,
        receive_id: Optional[str] = None,
        receive_id_type: Optional[str] = None,
        template: str = "blue",
    ) -> dict[str, Any]:
        rid = str(receive_id or self.config.receive_id or "").strip()
        if not rid:
            raise LarkError("缺少接收方 receive_id（chat_id / open_id / user_id / email）")
        payload = {
            "receive_id": rid,
            "msg_type": "interactive",
            "content": json.dumps(
                build_card(title, markdown, template=template), ensure_ascii=False
            ),
        }
        return self._api_call(
            self._messages_path(rid, receive_id_type or ""), payload
        )

    def reply_text(self, message_id: str, text: str) -> dict[str, Any]:
        """回复指定消息（/im/v1/messages/{message_id}/reply）。"""
        mid = str(message_id or "").strip()
        if not mid:
            raise LarkError("缺少 message_id")
        payload = {
            "msg_type": "text",
            "content": json.dumps({"text": _truncate(text)}, ensure_ascii=False),
        }
        return self._api_call(
            f"/im/v1/messages/{urllib.parse.quote(mid)}/reply", payload
        )

    # ---------- 自定义机器人 webhook ----------
    def _webhook_payload(self, msg_type: str, key: str, value: Any) -> dict[str, Any]:
        payload: dict[str, Any] = {"msg_type": msg_type, key: value}
        if self.config.webhook_secret:
            ts = str(int(time.time()))
            string_to_sign = f"{ts}\n{self.config.webhook_secret}"
            sign = base64.b64encode(
                hmac.new(string_to_sign.encode("utf-8"), b"", hashlib.sha256).digest()
            ).decode("utf-8")
            payload["timestamp"] = ts
            payload["sign"] = sign
        return payload

    @staticmethod
    def _check_webhook_result(data: Any) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise LarkError("自定义机器人响应格式异常")
        code = data.get("code", data.get("StatusCode", 0))
        if code not in (0, None):
            msg = data.get("msg") or data.get("StatusMessage") or "未知错误"
            raise LarkError(f"自定义机器人发送失败 {code}: {msg}")
        return data

    def send_webhook(self, text: str) -> dict[str, Any]:
        url = (self.config.webhook_url or "").strip()
        if not url:
            raise LarkError("缺少 webhook_url（自定义机器人地址）")
        payload = self._webhook_payload("text", "content", {"text": _truncate(text)})
        return self._check_webhook_result(self._transport(url, payload, {}))

    def send_webhook_card(
        self, title: str, markdown: str, template: str = "blue"
    ) -> dict[str, Any]:
        url = (self.config.webhook_url or "").strip()
        if not url:
            raise LarkError("缺少 webhook_url（自定义机器人地址）")
        payload = self._webhook_payload(
            "interactive", "card", build_card(title, markdown, template=template)
        )
        return self._check_webhook_result(self._transport(url, payload, {}))

    # ---------- 统一出站 ----------
    def send(
        self,
        text: str,
        *,
        receive_id: Optional[str] = None,
        receive_id_type: Optional[str] = None,
        card_title: Optional[str] = None,
        template: str = "blue",
    ) -> dict[str, Any]:
        """有 app 凭证 + 接收方走应用机器人，否则走自定义机器人 webhook。"""
        has_app = bool(self.config.app_id and self.config.app_secret)
        rid = str(receive_id or self.config.receive_id or "").strip()
        if has_app and rid:
            if card_title:
                return self.send_card(
                    card_title, text, receive_id=rid,
                    receive_id_type=receive_id_type, template=template,
                )
            return self.send_text(text, receive_id=rid, receive_id_type=receive_id_type)
        if self.config.webhook_url:
            if card_title:
                return self.send_webhook_card(card_title, text, template=template)
            return self.send_webhook(text)
        if has_app and not rid:
            raise LarkError(
                "已配置 app_id/app_secret，但缺少接收方 --receive-id（oc_xxx / ou_xxx / 邮箱）"
            )
        raise LarkError(
            "未配置 Lark/飞书凭证：需要 --webhook-url，或 --app-id/--app-secret + --receive-id"
        )


# ─────────────────────────── 事件签名 / 解密 ───────────────────────────
def compute_event_signature(
    timestamp: str, nonce: str, encrypt_key: str, body: bytes | str
) -> str:
    """sha256(timestamp + nonce + encrypt_key + body) 十六进制。"""
    body_text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else body
    raw = f"{timestamp}{nonce}{encrypt_key}{body_text}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def verify_event_signature(
    timestamp: str, nonce: str, encrypt_key: str, body: bytes | str, signature: str
) -> bool:
    if not (timestamp and nonce and encrypt_key and signature):
        return False
    expected = compute_event_signature(timestamp, nonce, encrypt_key, body)
    return hmac.compare_digest(expected, str(signature).strip().lower())


def decrypt_event(encrypt_b64: str, encrypt_key: str) -> str:
    """解密飞书事件密文（AES-256-CBC，key=SHA256(encrypt_key)，iv=key[:16]）。"""
    try:
        return decrypt_event_payload(encrypt_b64, encrypt_key)
    except ValueError as e:
        raise LarkError(str(e)) from e


# ─────────────────────────── 事件解析 ───────────────────────────
@dataclass
class LarkMessage:
    event_id: str = ""
    message_id: str = ""
    chat_id: str = ""
    chat_type: str = ""
    sender_open_id: str = ""
    sender_type: str = "user"
    message_type: str = "text"
    text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "event_id": self.event_id,
            "message_id": self.message_id,
            "chat_id": self.chat_id,
            "chat_type": self.chat_type,
            "sender_open_id": self.sender_open_id,
            "sender_type": self.sender_type,
            "message_type": self.message_type,
            "text": self.text,
        }


_MENTION_RE = re.compile(r"@_user_\d+")


def _strip_mentions(text: str) -> str:
    return _MENTION_RE.sub(" ", text or "").replace("\u00a0", " ").strip()


def _extract_post_text(content: Any) -> str:
    """富文本（post）消息：提取标题与各段落纯文本。"""
    if not isinstance(content, dict):
        return ""
    body = content
    if "content" not in body:
        picked = None
        for key in ("zh_cn", "en_us", "ja_jp"):
            if isinstance(body.get(key), dict):
                picked = body[key]
                break
        if picked is None:
            for v in body.values():
                if isinstance(v, dict) and "content" in v:
                    picked = v
                    break
        body = picked or {}
    lines: list[str] = []
    title = str(body.get("title") or "").strip()
    if title:
        lines.append(title)
    for para in body.get("content") or []:
        if not isinstance(para, list):
            continue
        segs: list[str] = []
        for elem in para:
            if not isinstance(elem, dict):
                continue
            tag = elem.get("tag")
            if tag in ("text", "a"):
                segs.append(str(elem.get("text") or ""))
            elif tag == "at":
                segs.append("@" + str(elem.get("user_name") or ""))
            elif tag == "code_block":
                segs.append(str(elem.get("text") or ""))
        line = "".join(segs).strip()
        if line:
            lines.append(line)
    return _strip_mentions("\n".join(lines))


def extract_message_text(message: dict[str, Any]) -> str:
    """从事件 message 里提取纯文本指令（text / post）。"""
    if not isinstance(message, dict):
        return ""
    mtype = str(message.get("message_type") or "")
    raw = message.get("content") or ""
    content: Any = raw
    if isinstance(raw, str):
        try:
            content = json.loads(raw) if raw else {}
        except (ValueError, TypeError):
            content = {"text": raw}
    if mtype == "text" or (not mtype and isinstance(content, dict) and "text" in content):
        txt = content.get("text", "") if isinstance(content, dict) else ""
        return _strip_mentions(str(txt))
    if mtype == "post":
        return _extract_post_text(content)
    return ""


def parse_lark_event(payload: dict[str, Any]) -> Optional[LarkMessage]:
    """解析 im.message.receive_v1（v2.0 与 v1.0 兼容），非消息事件返回 None。"""
    if not isinstance(payload, dict):
        return None

    header = payload.get("header")
    event = payload.get("event")
    if isinstance(header, dict) and isinstance(event, dict):
        etype = str(header.get("event_type") or payload.get("type") or "")
        if etype != "im.message.receive_v1":
            return None
        message = event.get("message")
        if not isinstance(message, dict):
            return None
        sender = event.get("sender") or {}
        sender_id = sender.get("sender_id") or {} if isinstance(sender, dict) else {}
        return LarkMessage(
            event_id=str(header.get("event_id") or ""),
            message_id=str(message.get("message_id") or ""),
            chat_id=str(message.get("chat_id") or ""),
            chat_type=str(message.get("chat_type") or ""),
            sender_open_id=str(sender_id.get("open_id") or ""),
            sender_type=str((sender or {}).get("sender_type") or "user"),
            message_type=str(message.get("message_type") or ""),
            text=extract_message_text(message),
        )

    # v1.0 事件格式：{"uuid":..., "token":..., "type":"event_callback",
    #                 "event": {"type":"message", "message": {...}, "sender": {...}}}
    if isinstance(event, dict) and event.get("type") == "message":
        message = event.get("message")
        if not isinstance(message, dict):
            return None
        sender = event.get("sender") or {}
        sender_id = sender.get("sender_id") or {} if isinstance(sender, dict) else {}
        return LarkMessage(
            event_id=str(payload.get("uuid") or ""),
            message_id=str(message.get("message_id") or ""),
            chat_id=str(message.get("chat_id") or ""),
            chat_type=str(message.get("chat_type") or ""),
            sender_open_id=str(sender_id.get("open_id") or ""),
            sender_type=str((sender or {}).get("sender_type") or "user"),
            message_type=str(message.get("message_type") or ""),
            text=extract_message_text(message),
        )
    return None


def extract_event_token(payload: dict[str, Any]) -> str:
    if not isinstance(payload, dict):
        return ""
    header = payload.get("header")
    if isinstance(header, dict) and header.get("token"):
        return str(header["token"])
    if payload.get("token"):
        return str(payload["token"])
    return ""


@dataclass
class EventDecision:
    """对（已解密）事件负载的判定结果。"""

    status: int
    body: dict[str, Any]
    message: Optional[LarkMessage] = None
    challenge: bool = False


def inspect_event_payload(payload: dict[str, Any], config: LarkConfig) -> EventDecision:
    """处理 url_verification / token 校验 / 消息解析（不涉及签名与解密）。"""
    if not isinstance(payload, dict):
        return EventDecision(400, {"code": 400, "msg": "请求体格式异常"})

    # 1) URL 校验握手
    if payload.get("type") == "url_verification":
        if config.verification_token and str(payload.get("token") or "") != config.verification_token:
            return EventDecision(403, {"code": 403, "msg": "invalid verification token"})
        return EventDecision(200, {"challenge": payload.get("challenge", "")}, challenge=True)

    # 2) verification_token 校验
    if config.verification_token:
        if extract_event_token(payload) != config.verification_token:
            return EventDecision(401, {"code": 401, "msg": "invalid verification token"})

    # 3) 消息事件解析
    msg = parse_lark_event(payload)
    if msg is None:
        return EventDecision(200, {"code": 0, "msg": "ignored"})
    return EventDecision(200, {"code": 0, "msg": "ok"}, message=msg)


def _header(headers: Mapping[str, str] | Any, name: str) -> str:
    try:
        val = headers.get(name)
        if val:
            return str(val)
    except AttributeError:
        pass
    items = headers.items() if hasattr(headers, "items") else []
    target = name.lower()
    for k, v in items:
        if str(k).lower() == target and v:
            return str(v)
    return ""


def decode_event_request(
    body: bytes, headers: Mapping[str, str] | Any, config: LarkConfig
) -> tuple[Optional[dict[str, Any]], int, str]:
    """校验请求签名、按需解密并解析 JSON。成功返回 (payload, 200, "")。"""
    text = (body or b"").decode("utf-8", errors="replace").strip()
    if not text:
        return None, 400, "空请求体"

    if config.encrypt_key:
        ts = _header(headers, "X-Lark-Request-Timestamp")
        nonce = _header(headers, "X-Lark-Request-Nonce")
        sig = _header(headers, "X-Lark-Signature")
        if not (ts and nonce and sig):
            return None, 403, "缺少签名头（X-Lark-Request-Timestamp / Nonce / Signature）"
        if not verify_event_signature(ts, nonce, config.encrypt_key, body, sig):
            return None, 403, "签名校验失败"

    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None, 400, "请求体不是合法 JSON"
    if not isinstance(data, dict):
        return None, 400, "请求体格式异常"

    if "encrypt" in data:
        if not config.encrypt_key:
            return None, 400, "收到加密事件但未配置 encrypt_key"
        try:
            plain = decrypt_event(str(data.get("encrypt") or ""), config.encrypt_key)
        except LarkError as e:
            return None, 400, f"事件解密失败: {e}"
        try:
            data = json.loads(plain)
        except (ValueError, TypeError):
            return None, 400, "解密后内容不是合法 JSON"
        if not isinstance(data, dict):
            return None, 400, "解密后内容格式异常"
    return data, 200, ""


# ─────────────────────────── 指令处理 ───────────────────────────
def handle_message(text: str, chat_id: str = "") -> str:
    """Lark / 飞书指令入口：复用 Telegram 的指令引擎，仅替换帮助文案。"""
    from .telegram import handle_message as _dispatch

    return _dispatch(text, chat_id, help_text=LARK_HELP_TEXT)


# ─────────────────────────── 事件回调 HTTP 服务 ───────────────────────────
class LarkEventServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        addr: tuple[str, int],
        config: LarkConfig,
        *,
        bot: Optional[LarkBot] = None,
        handler: Optional[Callable[[str, str], str]] = None,
        async_dispatch: bool = True,
        log_fn: Optional[Callable[[str], None]] = None,
    ):
        self.config = config
        self.bot = bot if bot is not None else LarkBot(config)
        self.handler = handler or handle_message
        self.async_dispatch = async_dispatch
        self.log_fn = log_fn
        self.stats = {
            "received": 0,
            "replied": 0,
            "ignored": 0,
            "duplicates": 0,
            "errors": 0,
            "last_error": "",
        }
        self._stats_lock = threading.Lock()
        self._seen: dict[str, float] = {}
        self._seen_lock = threading.Lock()
        super().__init__(addr, LarkEventHandler)

    # ---- 统计 ----
    def bump(self, key: str, n: int = 1, error: str = "") -> None:
        with self._stats_lock:
            self.stats[key] = int(self.stats.get(key, 0)) + n
            if error:
                self.stats["last_error"] = error

    def log(self, message: str) -> None:
        if self.log_fn:
            self.log_fn(message)

    # ---- 去重 ----
    def is_duplicate(self, key: str) -> bool:
        if not key:
            return False
        now = time.time()
        with self._seen_lock:
            if key in self._seen:
                return True
            self._seen[key] = now
            if len(self._seen) > 2048:
                cutoff = now - 3600
                self._seen = {k: v for k, v in self._seen.items() if v >= cutoff}
                if len(self._seen) > 2048:
                    self._seen = dict(list(self._seen.items())[-1024:])
        return False

    # ---- 业务处理 ----
    def dispatch_message(self, msg: LarkMessage) -> str:
        """执行指令并回复；返回回复文本（失败/忽略返回空串）。"""
        if msg.sender_type and msg.sender_type != "user":
            self.bump("ignored")
            return ""
        if not msg.text:
            self.bump("ignored")
            return ""
        try:
            reply = self.handler(msg.text, msg.chat_id)
        except Exception as e:  # 指令异常也回复用户，不能静默
            reply = f"❌ 处理异常：{type(e).__name__}: {e}"
            self.bump("errors", error=str(e))
        if not reply:
            return ""
        try:
            if self.config.use_card:
                self.bot.send_card("🪨 Alphalith · 慧投", reply, receive_id=msg.chat_id)
            else:
                self.bot.send_text(reply, receive_id=msg.chat_id)
        except Exception as e:
            self.bump("errors", error=f"reply failed: {type(e).__name__}: {e}")
            self.log(f"reply failed: {e}")
            return reply
        self.bump("replied")
        return reply


class LarkEventHandler(BaseHTTPRequestHandler):
    server_version = "AlphalithLark/0.7"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        srv = getattr(self.server, "log_fn", None)
        if srv:
            srv(fmt % args)

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (ValueError, TypeError):
            raise LarkError("Content-Length 非法")
        if length < 0 or length > 2 * 1024 * 1024:
            raise LarkError("请求体过大或长度非法")
        return self.rfile.read(length) if length else b""

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        srv: LarkEventServer = self.server
        if path == "/health":
            from . import __version__

            with srv._stats_lock:
                stats = dict(srv.stats)
            self._send_json(200, {
                "status": "ok",
                "service": "alphalith-lark",
                "version": __version__,
                "domain": srv.config.domain,
                "callback_paths": sorted(EVENT_PATHS),
                "encrypted": bool(srv.config.encrypt_key),
                "stats": stats,
            })
            return
        self._send_json(404, {"code": 404, "msg": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        srv: LarkEventServer = self.server
        if path not in EVENT_PATHS:
            self._send_json(404, {"code": 404, "msg": "not found"})
            return
        try:
            body = self._read_body()
        except LarkError as e:
            srv.bump("errors", error=str(e))
            self._send_json(413, {"code": 413, "msg": str(e)})
            return

        srv.bump("received")
        payload, status, error = decode_event_request(body, self.headers, srv.config)
        if payload is None:
            srv.bump("errors", error=error)
            self._send_json(status, {"code": status, "msg": error})
            return

        decision = inspect_event_payload(payload, srv.config)
        if decision.message is None:
            if decision.body.get("msg") == "ignored":
                srv.bump("ignored")
            elif decision.status >= 400:
                srv.bump("errors", error=str(decision.body.get("msg", "")))
            self._send_json(decision.status, decision.body)
            return

        msg = decision.message
        if srv.is_duplicate(msg.message_id or msg.event_id):
            srv.bump("duplicates")
            self._send_json(200, {"code": 0, "msg": "duplicate"})
            return

        if srv.async_dispatch:
            # 先 200 应答，再后台分析，避免飞书等待超时重试
            threading.Thread(
                target=srv.dispatch_message, args=(msg,), daemon=True,
                name="alphalith-lark-reply",
            ).start()
            self._send_json(200, {"code": 0, "msg": "accepted"})
            return

        reply = srv.dispatch_message(msg)
        self._send_json(200, {"code": 0, "msg": "ok", "replied": bool(reply)})


def run_lark_event_server(
    config: Optional[LarkConfig] = None,
    *,
    bot: Optional[LarkBot] = None,
    handler: Optional[Callable[[str, str], str]] = None,
    async_dispatch: bool = True,
    log_fn: Optional[Callable[[str], None]] = None,
) -> tuple[LarkEventServer, threading.Thread]:
    """启动事件回调服务（后台线程），返回 (server, thread)。"""
    cfg = config or LarkConfig()
    server = LarkEventServer(
        (cfg.host, cfg.port), cfg,
        bot=bot, handler=handler, async_dispatch=async_dispatch, log_fn=log_fn,
    )
    t = threading.Thread(
        target=server.serve_forever, daemon=True, name="alphalith-lark-events"
    )
    t.start()
    return server, t
