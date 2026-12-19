"""
TradingView Webhook receiver — v0.6 轻量零依赖 HTTP 服务（stdlib only）。

功能：
  POST /webhook/tradingview   接收 TradingView 告警（JSON 或纯文本告警消息）
      - 支持 {{ticker}} / {{strategy.order.action}} 等占位符拼出的 JSON 告警
      - 支持 SSE:/SZSE:/HKEX:/NASDAQ:/NYSE: 交易所前缀 → alphalith 代码
      - 可选 secret 校验（查询参数 ?secret= / 请求头 X-Webhook-Secret / JSON 字段 secret）
      - 落库 SQLite，可选自动跑 analyze()，可选推送 Telegram
  GET  /health                健康检查
  GET  /alerts?limit=20       最近告警记录（配置了 secret 时同样校验）

启动：
    alphalith webhook --port 8787 --secret my-pass --telegram-token ... --telegram-chat-id ...

环境变量：
    ALPHALITH_WEBHOOK_DB_PATH   覆盖 webhook.db 路径（默认 ~/.alphalith/webhook.db）
    TRADINGVIEW_WEBHOOK_SECRET  默认 secret
    TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID  默认 Telegram 推送目标
"""
from __future__ import annotations

import json
import os
import re
import secrets as _secrets
import sqlite3
import threading
import urllib.parse
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Optional

from .market import UnknownSymbolError, detect_market

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8787
MAX_BODY_BYTES = 1024 * 1024  # 1MB

# TradingView 交易所前缀 → alphalith 市场
_CN_EXCHANGES = {"SSE", "SHSE", "SH", "XSHG", "SZSE", "SZ", "XSHE"}
_HK_EXCHANGES = {"HKEX", "HK", "XHKG"}
_US_EXCHANGES = {"NASDAQ", "NYSE", "AMEX", "ARCA", "BATS", "US"}
_SUPPORTED_EXCHANGES = _CN_EXCHANGES | _HK_EXCHANGES | _US_EXCHANGES

ACTION_ALIASES = {
    "buy": "buy",
    "long": "buy",
    "buy_long": "buy",
    "sell": "sell",
    "short": "sell",
    "sell_short": "sell",
}

WEBHOOK_PATHS = {
    "/webhook",
    "/webhook/tradingview",
    "/api/webhook/tradingview",
}
ALERTS_PATHS = {"/alerts", "/webhook/alerts", "/api/webhook/alerts"}


class WebhookPayloadError(ValueError):
    """告警负载无法解析（缺 symbol / 不支持的交易所等）。"""


# ─────────────────────────── 数据模型 ───────────────────────────
@dataclass
class WebhookEvent:
    """标准化后的 TradingView 告警事件。"""

    id: str
    received_at: str
    source: str = "tradingview"
    symbol: str = ""            # 归一化后可直接喂给 analyze() 的代码
    raw_symbol: str = ""        # TradingView 原始 ticker（如 NASDAQ:NVDA）
    action: str = "alert"       # buy | sell | alert
    price: Optional[float] = None
    strategy: str = ""
    interval: str = ""
    message: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "received_at": self.received_at,
            "source": self.source,
            "symbol": self.symbol,
            "raw_symbol": self.raw_symbol,
            "action": self.action,
            "price": self.price,
            "strategy": self.strategy,
            "interval": self.interval,
            "message": self.message,
        }


@dataclass
class WebhookConfig:
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    secret: str = ""
    depth: str = "quick"
    analyze: bool = True
    persist: bool = False
    telegram_token: str = ""
    telegram_chat_id: str = ""
    # v0.7: Lark / 飞书 推送（自定义机器人 webhook 或应用机器人）
    lark_webhook_url: str = ""
    lark_webhook_secret: str = ""
    lark_app_id: str = ""
    lark_app_secret: str = ""
    lark_receive_id: str = ""
    lark_domain: str = "feishu"


# ─────────────────────────── 解析 ───────────────────────────
def normalize_tradingview_symbol(raw: str) -> str:
    """把 TradingView ticker 归一化成 alphalith 可识别的代码。

    Examples:
        NASDAQ:NVDA   → NASDAQ:NVDA
        SSE:600519    → 600519          (detect_market → 600519.SS)
        SZSE:000001   → 000001          (detect_market → 000001.SZ)
        HKEX:700      → 0700.HK
        HKEX:9988     → 9988.HK
        600519 / NVDA / 0700.HK 原样返回

    Raises:
        WebhookPayloadError: 空标的或 TradingView 交易所不在支持范围。
    """
    s = (raw or "").strip()
    if not s:
        raise WebhookPayloadError("缺少标的代码（symbol / ticker）")
    if "{{" in s or "}}" in s:
        raise WebhookPayloadError(
            f"占位符未被 TradingView 替换：{raw}（检查告警消息模板）"
        )

    if ":" in s:
        exch, code = s.split(":", 1)
        exch = exch.strip().upper()
        code = code.strip().upper()
        if not code:
            raise WebhookPayloadError(f"交易所前缀缺少代码：{raw}")
        if exch in _CN_EXCHANGES:
            # 交给 detect_market 按代码前缀判定 SS/SZ/BJ
            return code
        if exch in _HK_EXCHANGES:
            digits = code.lstrip("0") or "0"
            if digits.isdigit():
                return f"{digits.zfill(4)}.HK"
            return f"{code}.HK"
        if exch in _US_EXCHANGES:
            prefix = exch if exch in ("NASDAQ", "NYSE") else "NASDAQ"
            return f"{prefix}:{code}"
        raise WebhookPayloadError(
            f"不支持的交易所 {exch}（支持 SSE/SZSE/HKEX/NASDAQ/NYSE 等）：{raw}"
        )

    # 已带市场后缀
    if s.upper().endswith((".HK", ".SS", ".SZ", ".SH", ".BJ")):
        return s.upper()
    if s.isdigit():
        return s  # 6 位 A 股 / 4-5 位港股数字交给 detect_market
    return s


def _to_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _first(payload: dict[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in payload and payload[k] not in (None, ""):
            return payload[k]
    return None


_TEXT_SYMBOL_RE = re.compile(
    r"\b([A-Z]{2,10}:[A-Z0-9._-]+)\b"
    r"|\b([0-9]{6}\.(?:SS|SZ|SH|BJ))\b"
    r"|\b([0-9]{4,5}\.HK)\b"
)
_TEXT_ACTION_RE = re.compile(r"\b(buy|sell|long|short)\b", re.IGNORECASE)
_TEXT_PRICE_RE = re.compile(r"(?:@|price[=: ]+)\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)


def parse_tradingview_payload(payload: dict[str, Any] | str) -> WebhookEvent:
    """解析 TradingView 告警（JSON 对象或纯文本告警消息）为 WebhookEvent。

    TradingView 告警框里可直接写 JSON，例如：
        {"symbol":"{{ticker}}","action":"{{strategy.order.action}}",
         "price":"{{close}}","strategy":"{{strategy}}","interval":"{{interval}}"}
    也可以只写纯文本，如 "NASDAQ:NVDA buy @ 145.2"。

    Raises:
        WebhookPayloadError: 负载缺标的 / 交易所不支持 / 类型非法。
    """
    raw: dict[str, Any]
    if isinstance(payload, str):
        text = payload.strip()
        parsed: Any = None
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
            except (ValueError, TypeError):
                parsed = None
        if isinstance(parsed, dict):
            raw = parsed
        else:
            raw = {"message": text}
    elif isinstance(payload, dict):
        raw = payload
    else:
        raise WebhookPayloadError("告警负载必须是 JSON 对象或纯文本")

    # 有些配置会把 JSON 字符串放在 message 字段里
    msg = _first(raw, "message", "text", "note", "comment", "content")
    if isinstance(msg, str) and msg.strip().startswith("{"):
        try:
            inner = json.loads(msg)
            if isinstance(inner, dict):
                merged = dict(raw)
                merged.pop("message", None)
                merged.update(inner)
                raw = merged
                msg = _first(raw, "message", "text", "note", "comment", "content")
        except (ValueError, TypeError):
            pass

    message = str(msg) if msg is not None else ""

    raw_symbol = _first(
        raw, "symbol", "ticker", "order_symbol", "tickerid", "pair",
    )
    if raw_symbol is None and message:
        m = _TEXT_SYMBOL_RE.search(message.upper())
        if m:
            raw_symbol = next(g for g in m.groups() if g)
    if raw_symbol is None:
        raise WebhookPayloadError("缺少标的代码（symbol / ticker）")
    symbol = normalize_tradingview_symbol(str(raw_symbol))

    # 动作：优先结构化字段，其次纯文本关键词
    action_raw = _first(
        raw, "action", "side", "order_action", "orderAction",
        "strategy.order.action", "order.action", "strategy_order_action",
    )
    if action_raw is None:
        strat = raw.get("strategy")
        if isinstance(strat, dict):
            order = strat.get("order") if isinstance(strat.get("order"), dict) else strat
            action_raw = _first(order, "action", "side")
    if action_raw is None and message:
        am = _TEXT_ACTION_RE.search(message)
        if am:
            action_raw = am.group(1)
    action = "alert"
    if action_raw is not None:
        key = str(action_raw).strip().lower().replace(" ", "_")
        action = ACTION_ALIASES.get(key, "alert")

    price = _to_float(_first(
        raw, "price", "order_price", "orderPrice", "close", "close_price",
        "last", "last_price", "price_close", "strategy.order.price", "strategy.order.price",
    ))
    if price is None and message:
        pm = _TEXT_PRICE_RE.search(message)
        if pm:
            price = _to_float(pm.group(1))

    strategy_val = raw.get("strategy")
    if isinstance(strategy_val, dict):
        strategy = str(
            _first(strategy_val, "name", "id", "strategy") or ""
        )
    else:
        strategy = str(
            _first(raw, "strategy", "strategy_name", "name") or ""
        )
    interval = str(_first(raw, "interval", "timeframe", "resolution") or "")
    now = datetime.now(timezone.utc).isoformat()

    return WebhookEvent(
        id="WH-" + uuid.uuid4().hex[:12].upper(),
        received_at=now,
        source="tradingview",
        symbol=symbol,
        raw_symbol=str(raw_symbol),
        action=action,
        price=price,
        strategy=strategy,
        interval=interval,
        message=message,
        raw=raw,
    )


def check_secret(
    expected: str,
    *,
    query: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, Any]] = None,
    payload: Optional[dict[str, Any]] = None,
) -> bool:
    """校验 webhook secret；expected 为空表示不校验（本机自用模式）。"""
    if not expected:
        return True
    supplied: Optional[str] = None
    if query:
        for k in ("secret", "token", "passphrase"):
            if query.get(k):
                supplied = str(query[k])
                break
    if supplied is None and headers:
        for k in ("X-Webhook-Secret", "X-Alpha-Secret", "X-TradingView-Secret"):
            v = headers.get(k)
            if v:
                supplied = str(v)
                break
    if supplied is None and isinstance(payload, dict):
        for k in ("secret", "passphrase", "token"):
            if payload.get(k):
                supplied = str(payload[k])
                break
    if supplied is None:
        return False
    return _secrets.compare_digest(supplied, expected)


# ─────────────────────────── SQLite 存储 ───────────────────────────
def _db_path() -> Path:
    p = os.getenv("ALPHALITH_WEBHOOK_DB_PATH")
    if p:
        return Path(p).expanduser()
    return Path.home() / ".alphalith" / "webhook.db"


def _connect() -> sqlite3.Connection:
    p = _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS webhook_events (
            id TEXT PRIMARY KEY,
            received_at TEXT NOT NULL,
            source TEXT NOT NULL,
            symbol TEXT NOT NULL,
            raw_symbol TEXT,
            action TEXT,
            price REAL,
            strategy TEXT,
            interval TEXT,
            message TEXT,
            processed INTEGER DEFAULT 0,
            decision_id TEXT,
            analysis_json TEXT,
            error TEXT,
            raw_json TEXT
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_wh_events_ts "
        "ON webhook_events(received_at DESC)"
    )
    return conn


def save_event(
    ev: WebhookEvent,
    *,
    decision_id: str = "",
    analysis: Optional[dict[str, Any]] = None,
    error: str = "",
) -> bool:
    """落库一条告警事件；失败静默返回 False（不阻塞 HTTP 响应）。"""
    try:
        with _connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO webhook_events
                (id, received_at, source, symbol, raw_symbol, action, price,
                 strategy, interval, message, processed, decision_id,
                 analysis_json, error, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ev.id,
                    ev.received_at,
                    ev.source,
                    ev.symbol,
                    ev.raw_symbol,
                    ev.action,
                    ev.price,
                    ev.strategy,
                    ev.interval,
                    ev.message,
                    1 if (decision_id or analysis) else 0,
                    decision_id,
                    json.dumps(analysis, ensure_ascii=False, default=str)
                    if analysis else "",
                    error,
                    json.dumps(ev.raw, ensure_ascii=False, default=str),
                ),
            )
        return True
    except Exception:
        return False


def list_events(limit: int = 20, symbol: Optional[str] = None) -> list[dict[str, Any]]:
    """最近 N 条告警（按接收时间倒序）。"""
    try:
        limit = max(1, min(int(limit), 200))
        with _connect() as conn:
            cur = conn.cursor()
            if symbol:
                cur.execute(
                    "SELECT id, received_at, source, symbol, raw_symbol, action, price, "
                    "strategy, interval, message, processed, decision_id, error "
                    "FROM webhook_events WHERE symbol=? "
                    "ORDER BY received_at DESC LIMIT ?",
                    (symbol, limit),
                )
            else:
                cur.execute(
                    "SELECT id, received_at, source, symbol, raw_symbol, action, price, "
                    "strategy, interval, message, processed, decision_id, error "
                    "FROM webhook_events ORDER BY received_at DESC LIMIT ?",
                    (limit,),
                )
            cols = [d[0] for d in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
    except Exception:
        return []


# ─────────────────────────── 处理 ───────────────────────────
def _pct(a: float, b: float) -> float:
    return (a - b) / b * 100 if b else 0.0


def format_webhook_alert(
    ev: WebhookEvent,
    analysis: Optional[dict[str, Any]] = None,
    error: str = "",
) -> str:
    """把告警（+ 可选分析结果）格式化成 Telegram/IM 文本。"""
    act = {"buy": "🟢 买入信号", "sell": "🔴 卖出信号"}.get(ev.action, "🔔 价格提醒")
    lines = [
        f"📡 TradingView 告警 · {act}",
        f"标的：{ev.symbol}" + (f"（{ev.raw_symbol}）" if ev.raw_symbol and ev.raw_symbol != ev.symbol else ""),
    ]
    if ev.price is not None:
        lines.append(f"价格：{ev.price}")
    if ev.strategy:
        lines.append(f"策略：{ev.strategy}")
    if ev.interval:
        lines.append(f"周期：{ev.interval}")
    if ev.message:
        lines.append(f"原文：{ev.message[:200]}")
    if error:
        lines.append(f"⚠️ 处理异常：{error}")
    if analysis:
        a = analysis
        cur = {"CNY": "¥", "HKD": "HK$", "USD": "$"}.get(a.get("currency", ""), "")
        act_cn = {"buy": "买入", "sell": "卖出", "hold": "持有"}.get(a.get("action", ""), a.get("action", ""))
        lines.append("")
        lines.append(
            f"🪨 投研委员会：{act_cn} · 置信度 {float(a.get('confidence', 0)):.0%}"
        )
        if a.get("entry_price"):
            lines.append(
                f"入场 {cur}{a['entry_price']:.2f} · 止损 {cur}{a['stop_loss']:.2f} "
                f"· 止盈 {cur}{a['take_profit']:.2f}"
            )
        if a.get("reasoning"):
            lines.append(f"理由：{str(a['reasoning'])[:300]}")
    lines.append("📜 决策已封存于立石（Sealed in the Bedrock）")
    return "\n".join(lines)


def _compact_analysis(d: Any) -> dict[str, Any]:
    return {
        "id": d.id,
        "symbol": d.symbol,
        "market": d.market.value if hasattr(d.market, "value") else str(d.market),
        "currency": d.currency,
        "action": d.action,
        "confidence": float(d.confidence),
        "entry_price": float(d.entry_price),
        "stop_loss": float(d.stop_loss),
        "take_profit": float(d.take_profit),
        "suggested_shares": int(d.suggested_shares),
        "reasoning": d.reasoning,
        "signal_score_total": (d.extra or {}).get("signal_score_total"),
    }


def process_event(
    ev: WebhookEvent,
    *,
    analyze: bool = True,
    depth: str = "quick",
    persist: bool = False,
    analyzer: Optional[Callable[..., Any]] = None,
    notifier: Optional[Callable[[str], Any]] = None,
) -> dict[str, Any]:
    """处理一条告警：校验标的 → 可选 analyze() → 落库 → 可选通知。

    Returns:
        {"ok": bool, "id": ..., "event": {...}, "analysis": {...}?, "notify": bool, "error"?: str}
    """
    analysis: Optional[dict[str, Any]] = None
    error = ""

    # 1) 标的校验并归一化为标准代码（600519.SS / 0700.HK / NASDAQ:NVDA）
    try:
        _market, normalized = detect_market(ev.symbol)
        ev.symbol = normalized
    except (UnknownSymbolError, WebhookPayloadError) as e:
        result = {
            "ok": False,
            "id": ev.id,
            "event": ev.to_dict(),
            "notify": False,
            "error": str(e),
        }
        save_event(ev, error=str(e))
        return result

    result: dict[str, Any] = {
        "ok": True,
        "id": ev.id,
        "event": ev.to_dict(),
        "notify": False,
    }

    # 2) 可选自动分析
    if analyze:
        try:
            if analyzer is None:
                from .core import analyze as _default_analyze
                analyzer = _default_analyze
            d = analyzer(ev.symbol, depth=depth, persist=persist)
            analysis = _compact_analysis(d)
            result["analysis"] = analysis
        except Exception as e:  # 分析失败不拒收告警
            error = f"分析失败：{type(e).__name__}: {e}"
            result["analysis_error"] = error

    # 3) 落库
    save_event(
        ev,
        decision_id=(analysis or {}).get("id", ""),
        analysis=analysis,
        error=error,
    )

    # 4) 可选通知（Telegram 等）
    if notifier is not None:
        try:
            notifier(format_webhook_alert(ev, analysis, error))
            result["notify"] = True
        except Exception as e:
            result["notify"] = False
            result["notify_error"] = f"{type(e).__name__}: {e}"

    return result


def _build_notifier(cfg: WebhookConfig) -> Optional[Callable[[str], Any]]:
    """按配置组装推送器：Telegram 与 Lark/飞书可同时开启。"""
    notifiers: list[Callable[[str], Any]] = []

    if cfg.telegram_token and cfg.telegram_chat_id:
        from .telegram import TelegramBot, TelegramConfig

        tg_bot = TelegramBot(TelegramConfig(
            token=cfg.telegram_token, chat_id=str(cfg.telegram_chat_id),
        ))

        def _notify_telegram(text: str):
            return tg_bot.send_message(text, chat_id=str(cfg.telegram_chat_id))

        notifiers.append(_notify_telegram)

    lark_has_webhook = bool(cfg.lark_webhook_url)
    lark_has_app = bool(cfg.lark_app_id and cfg.lark_app_secret and cfg.lark_receive_id)
    if lark_has_webhook or lark_has_app:
        from .lark import LarkBot, LarkConfig

        lark_bot = LarkBot(LarkConfig(
            app_id=cfg.lark_app_id,
            app_secret=cfg.lark_app_secret,
            domain=cfg.lark_domain or "feishu",
            receive_id=cfg.lark_receive_id,
            webhook_url=cfg.lark_webhook_url,
            webhook_secret=cfg.lark_webhook_secret,
        ))

        def _notify_lark(text: str):
            return lark_bot.send(text)

        notifiers.append(_notify_lark)

    if not notifiers:
        return None
    if len(notifiers) == 1:
        return notifiers[0]

    def _notify_all(text: str) -> list[Any]:
        results: list[Any] = []
        errors: list[str] = []
        for fn in notifiers:
            try:
                results.append(fn(text))
            except Exception as e:  # 单个渠道失败不影响其他渠道
                errors.append(f"{type(e).__name__}: {e}")
        if errors and not results:
            raise RuntimeError("; ".join(errors))
        return results

    return _notify_all


# ─────────────────────────── HTTP Server ───────────────────────────
class WebhookHandler(BaseHTTPRequestHandler):
    server_version = "AlphalithWebhook/0.7"
    protocol_version = "HTTP/1.1"

    # 静默默认 stderr 日志，可由 server.log_fn 接管
    def log_message(self, fmt: str, *args: Any) -> None:  # noqa: A003
        fn = getattr(self.server, "log_fn", None)
        if fn:
            fn("%s - %s" % (self.address_string(), fmt % args))

    def _send_json(self, code: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length > MAX_BODY_BYTES:
            raise WebhookPayloadError("请求体过大（>1MB）")
        return self.rfile.read(length) if length > 0 else b""

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Webhook-Secret")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        cfg: WebhookConfig = self.server.config

        if path == "/health":
            from . import __version__
            self._send_json(200, {
                "status": "ok",
                "service": "alphalith-webhook",
                "version": __version__,
                "analyze": cfg.analyze,
                "secret_required": bool(cfg.secret),
            })
            return

        if path in ALERTS_PATHS:
            if not check_secret(cfg.secret, query=query, headers=dict(self.headers)):
                self._send_json(401, {"ok": False, "error": "invalid secret"})
                return
            try:
                limit = int(query.get("limit", 20))
            except ValueError:
                limit = 20
            events = list_events(limit=limit, symbol=query.get("symbol"))
            self._send_json(200, {"ok": True, "count": len(events), "events": events})
            return

        self._send_json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
        cfg: WebhookConfig = self.server.config

        if path not in WEBHOOK_PATHS:
            self._send_json(404, {"ok": False, "error": "not found"})
            return

        try:
            raw_body = self._read_body()
        except WebhookPayloadError as e:
            self._send_json(413, {"ok": False, "error": str(e)})
            return

        text = raw_body.decode("utf-8", errors="replace").strip()
        payload: Any
        if not text:
            self._send_json(400, {"ok": False, "error": "空请求体"})
            return
        try:
            payload = json.loads(text)
        except (ValueError, TypeError):
            payload = text  # TradingView 纯文本告警

        if not check_secret(
            cfg.secret, query=query, headers=dict(self.headers),
            payload=payload if isinstance(payload, dict) else None,
        ):
            self._send_json(401, {"ok": False, "error": "invalid secret"})
            return

        try:
            ev = parse_tradingview_payload(payload)
        except WebhookPayloadError as e:
            self._send_json(400, {"ok": False, "error": str(e)})
            return

        result = process_event(
            ev,
            analyze=cfg.analyze,
            depth=cfg.depth,
            persist=cfg.persist,
            analyzer=getattr(self.server, "analyzer", None),
            notifier=getattr(self.server, "notifier", None),
        )
        self._send_json(200, result)


class AlphalithWebhookServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        addr: tuple[str, int],
        config: WebhookConfig,
        *,
        analyzer: Optional[Callable[..., Any]] = None,
        notifier: Optional[Callable[[str], Any]] = None,
        log_fn: Optional[Callable[[str], None]] = None,
    ):
        self.config = config
        self.analyzer = analyzer
        self.notifier = notifier if notifier is not None else _build_notifier(config)
        self.log_fn = log_fn
        super().__init__(addr, WebhookHandler)


def run_webhook_server(
    config: Optional[WebhookConfig] = None,
    *,
    analyzer: Optional[Callable[..., Any]] = None,
    notifier: Optional[Callable[[str], Any]] = None,
    log_fn: Optional[Callable[[str], None]] = None,
) -> tuple[AlphalithWebhookServer, threading.Thread]:
    """启动 webhook HTTP 服务（后台线程），返回 (server, thread)。"""
    cfg = config or WebhookConfig()
    server = AlphalithWebhookServer(
        (cfg.host, cfg.port), cfg,
        analyzer=analyzer, notifier=notifier, log_fn=log_fn,
    )
    t = threading.Thread(target=server.serve_forever, daemon=True,
                         name="alphalith-webhook")
    t.start()
    return server, t
