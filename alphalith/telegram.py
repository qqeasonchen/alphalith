"""
Telegram Bot — v0.6 零依赖（stdlib urllib）双向通道。

能力：
  1. 出站推送：send_message() —— 被 webhook / 外部脚本复用
  2. 入站机器人：长轮询 getUpdates，支持指令
       /analyze <标的> [quick|standard|deep]  投研分析
       /compare <标的1> <标的2> ...           跨市场对比
       /backtest <标的> [策略]                策略回测
       /id                                    查看 chat id
       /help                                  帮助

启动：
    alphalith telegram --token <BOT_TOKEN> --chat-id <CHAT_ID>
    alphalith telegram --token ... --test        # 发测试消息后退出
    alphalith telegram --token ... --once        # 处理一轮待办更新后退出

环境变量：TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Optional

from .backtest import STRATEGIES, render_backtest, run_backtest
from .comparison import CompareResult, compare
from .core import analyze
from .market import UnknownSymbolError
from .report import ACTION_LABEL, CURRENCY_SYM, MARKET_FLAG
from .schema import Decision

DEFAULT_API_BASE = "https://api.telegram.org"
MAX_MESSAGE_LEN = 4000
DEPTHS = ("quick", "standard", "deep")

HELP_TEXT = """🪨 Alphalith · 慧投 Bot 指令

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


class TelegramError(RuntimeError):
    """Telegram Bot API 调用失败。"""


# ─────────────────────────── 配置 ───────────────────────────
@dataclass
class TelegramConfig:
    token: str = ""
    chat_id: str = ""
    api_base: str = DEFAULT_API_BASE
    timeout: int = 20

    @classmethod
    def from_env(cls) -> "TelegramConfig":
        return cls(
            token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
            chat_id=os.getenv("TELEGRAM_CHAT_ID", ""),
            api_base=os.getenv("TELEGRAM_API_BASE", DEFAULT_API_BASE).rstrip("/"),
        )


# ─────────────────────────── HTTP 传输 ───────────────────────────
def _http_json(url: str, payload: dict[str, Any], timeout: int = 20) -> dict[str, Any]:
    """默认传输：POST JSON 到 Telegram Bot API（纯 urllib，零依赖）。"""
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json"},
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
        raise TelegramError(f"HTTP {e.code}: {text[:200]}") from e
    except (urllib.error.URLError, OSError) as e:
        raise TelegramError(f"网络错误: {e}") from e
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as e:
        raise TelegramError(f"响应不是合法 JSON: {text[:200]}") from e
    if not isinstance(data, dict):
        raise TelegramError("Telegram 响应格式异常")
    return data


class TelegramBot:
    """Telegram Bot API 最小客户端（可注入 transport 用于离线测试）。"""

    def __init__(
        self,
        config: TelegramConfig,
        transport: Optional[Callable[[str, dict[str, Any]], dict[str, Any]]] = None,
    ):
        self.config = config
        self._transport = transport or (
            lambda url, payload: _http_json(url, payload, timeout=config.timeout)
        )

    def _call(self, method: str, **params: Any) -> Any:
        if not self.config.token:
            raise TelegramError("缺少 Telegram Bot Token")
        url = f"{self.config.api_base.rstrip('/')}/bot{self.config.token}/{method}"
        data = self._transport(url, params)
        if not isinstance(data, dict) or not data.get("ok"):
            desc = (data or {}).get("description", "未知错误")
            raise TelegramError(f"Telegram {method} 失败: {desc}")
        return data.get("result")

    def get_me(self) -> dict[str, Any]:
        return self._call("getMe") or {}

    def send_message(
        self,
        text: str,
        chat_id: Optional[str] = None,
        **extra: Any,
    ) -> dict[str, Any]:
        cid = str(chat_id or self.config.chat_id or "").strip()
        if not cid:
            raise TelegramError("缺少 chat_id")
        msg = (text or "").strip()
        if not msg:
            msg = "（空消息）"
        if len(msg) > MAX_MESSAGE_LEN:
            msg = msg[: MAX_MESSAGE_LEN - 1] + "…"
        params: dict[str, Any] = {
            "chat_id": cid,
            "text": msg,
            "disable_web_page_preview": True,
        }
        params.update(extra)
        return self._call("sendMessage", **params) or {}

    def get_updates(self, offset: Optional[int] = None, timeout: int = 0) -> list[dict]:
        params: dict[str, Any] = {"timeout": int(timeout), "limit": 20}
        if offset is not None:
            params["offset"] = int(offset)
        result = self._call("getUpdates", **params)
        return result if isinstance(result, list) else []


# ─────────────────────────── 格式化 ───────────────────────────
def _md_escape(text: str) -> str:
    return (text or "").replace("*", "").replace("_", " ")


def format_decision(d: Decision, title: str = "🪨 Alphalith · 慧投 投研决策") -> str:
    """把 Decision 压成一条适合聊天阅读的消息。"""
    cur = CURRENCY_SYM.get(d.currency, "")
    flag = MARKET_FLAG.get(d.market.value, "")
    act = ACTION_LABEL.get(d.action, d.action)
    lines = [
        title,
        f"{flag} {d.symbol}",
        f"决策：{act} · 置信度 {d.confidence:.0%}",
    ]
    if d.entry_price:
        stop_pct = (d.stop_loss - d.entry_price) / d.entry_price * 100
        target_pct = (d.take_profit - d.entry_price) / d.entry_price * 100
        lines.append(f"入场：{cur}{d.entry_price:,.2f}")
        lines.append(
            f"止损：{cur}{d.stop_loss:,.2f} ({stop_pct:+.1f}%) · "
            f"止盈：{cur}{d.take_profit:,.2f} ({target_pct:+.1f}%)"
        )
    if d.suggested_shares:
        amount = d.suggested_shares * d.entry_price
        lines.append(f"建议仓位：{d.suggested_shares} 股 ≈ {cur}{amount:,.2f}")
    if d.fees and d.fees.total:
        lines.append(f"交易成本：{cur}{d.fees.total:,.2f}（盈亏平衡 {d.fees.breakeven_pct:.3f}%）")
    sig = (d.extra or {}).get("signal_score_total")
    if sig is not None:
        lines.append(f"资金流信号评分：{float(sig):+.2f}")
    if d.reasoning:
        lines.append("")
        lines.append("理由：")
        lines.append(_md_escape(str(d.reasoning))[:600])
    lines.append("")
    lines.append("📜 决策已封存于立石（Sealed in the Bedrock）")
    return "\n".join(lines)


def format_compare(res: CompareResult) -> str:
    """把跨市场对比结果压成聊天消息。"""
    if not res.rows:
        lines = ["⚖️ 跨市场对比：没有成功分析的标的"]
        for e in res.errors[:5]:
            lines.append(f"- {e['input']}: {e['error'][:120]}")
        return "\n".join(lines)

    lines = ["⚖️ Alphalith 跨市场对比", ""]
    for r in res.rows:
        cur = CURRENCY_SYM.get(r.currency, "")
        act = ACTION_LABEL.get(r.action, r.action)
        sig = "—" if r.signal_score is None else f"{r.signal_score:+.2f}"
        lines.append(
            f"{r.rank}. {r.symbol} · {act} {r.confidence:.0%} · "
            f"综合 {r.composite_score:+.2f} · 盈亏比 {r.risk_reward:.2f} · 信号 {sig}"
        )
    if res.winner:
        lines.append("")
        lines.append(f"🏆 相对最优：{res.winner}")
    if res.errors:
        lines.append("")
        lines.append(f"⚠️ 未参与对比：{', '.join(e['input'] for e in res.errors[:5])}")
    lines.append("")
    lines.append("📜 决策已封存于立石（Sealed in the Bedrock）")
    return "\n".join(lines)


# ─────────────────────────── 指令路由 ───────────────────────────
def parse_command(text: str) -> tuple[str, list[str]]:
    """解析 '/cmd@bot arg1 arg2' → (cmd, [args])；非指令返回 ('', [])。"""
    raw = (text or "").strip()
    if not raw.startswith("/"):
        return "", []
    parts = raw.split()
    head = parts[0][1:]
    cmd = head.split("@")[0].lower()
    return cmd, parts[1:]


def handle_message(text: str, chat_id: str = "", *, help_text: str = HELP_TEXT) -> str:
    """同步处理一条文本消息，返回回复文本（纯逻辑，便于测试）。

    help_text 允许其他平台（如 Lark/飞书）复用同一套指令引擎、只替换帮助文案。
    """
    cmd, args = parse_command(text)
    if not cmd:
        return "发送 /help 查看可用指令。"

    if cmd in ("start", "help"):
        return help_text

    if cmd == "id":
        return f"🆔 当前 chat id：{chat_id or '未知'}"

    if cmd == "analyze":
        if not args:
            return "用法：/analyze <标的> [quick|standard|deep]\n例：/analyze 600519 quick"
        symbol = args[0]
        depth = args[1].lower() if len(args) > 1 else "quick"
        if depth not in DEPTHS:
            return f"❌ 不支持的深度 `{depth}`，可选：quick / standard / deep"
        try:
            d = analyze(symbol, depth=depth, persist=False)
        except UnknownSymbolError as e:
            return f"❌ {e}"
        except Exception as e:
            return f"❌ 分析失败：{type(e).__name__}: {e}"
        return format_decision(d, title=f"🪨 Alphalith 投研决策（{depth}）")

    if cmd == "compare":
        if not args:
            return "用法：/compare <标的1> <标的2> ...\n例：/compare 600519 0700.HK NVDA"
        try:
            res = compare(args, depth="quick", persist=False)
        except Exception as e:
            return f"❌ 对比失败：{type(e).__name__}: {e}"
        return format_compare(res)

    if cmd == "backtest":
        if not args:
            return "用法：/backtest <标的> [策略]\n例：/backtest 600519 rsi"
        symbol = args[0]
        strategy = args[1].lower() if len(args) > 1 else "ma_cross"
        if strategy != "llm" and strategy not in STRATEGIES:
            allowed = "/".join(list(STRATEGIES) + ["llm"])
            return f"❌ 不支持的策略 `{strategy}`，可选：{allowed}"
        try:
            r = run_backtest(symbol, strategy=strategy)
        except UnknownSymbolError as e:
            return f"❌ {e}"
        except Exception as e:
            return f"❌ 回测失败：{type(e).__name__}: {e}"
        return render_backtest(r)[:MAX_MESSAGE_LEN]

    return f"未知指令 /{cmd}，发送 /help 查看用法。"


# ─────────────────────────── 长轮询 ───────────────────────────
class TelegramPoller:
    """Telegram 长轮询器：拉取更新 → handle_message → 回复。"""

    def __init__(
        self,
        bot: TelegramBot,
        allowed_chat_ids: Optional[Iterable[str]] = None,
        *,
        handler: Callable[[str, str], str] = handle_message,
        error_backoff: float = 5.0,
    ):
        self.bot = bot
        self.allowed_chat_ids = (
            {str(c).strip() for c in allowed_chat_ids if str(c).strip()}
            if allowed_chat_ids else None
        )
        self.handler = handler
        self.error_backoff = error_backoff
        self.offset: Optional[int] = None
        self.last_error: str = ""

    def poll_once(self, timeout: int = 0) -> int:
        """处理当前待办更新，返回成功回复的消息条数。"""
        updates = self.bot.get_updates(offset=self.offset, timeout=timeout)
        handled = 0
        for u in updates:
            if not isinstance(u, dict):
                continue
            uid = u.get("update_id")
            if isinstance(uid, int):
                self.offset = max(self.offset or 0, uid + 1)
            msg = u.get("message") or u.get("edited_message") or {}
            chat = msg.get("chat") or {}
            chat_id = str(chat.get("id", "")) if chat.get("id") is not None else ""
            text = msg.get("text") or ""
            if not chat_id or not text:
                continue
            if self.allowed_chat_ids is not None and chat_id not in self.allowed_chat_ids:
                continue
            try:
                reply = self.handler(text, chat_id)
            except Exception as e:
                reply = f"❌ 处理异常：{type(e).__name__}: {e}"
            try:
                self.bot.send_message(reply, chat_id=chat_id)
                handled += 1
            except TelegramError as e:
                self.last_error = str(e)
        return handled

    def poll_forever(
        self,
        timeout: int = 25,
        stop_event: Optional[Any] = None,
        sleep: float = 0.5,
    ) -> None:
        """阻塞轮询；stop_event（threading.Event）set 后退出。"""
        while True:
            if stop_event is not None and stop_event.is_set():
                return
            try:
                self.poll_once(timeout=timeout)
                self.last_error = ""
            except Exception as e:  # 网络抖动不退出
                self.last_error = f"{type(e).__name__}: {e}"
                wait = self.error_backoff
                if stop_event is not None:
                    if stop_event.wait(wait):
                        return
                else:
                    time.sleep(wait)
                continue
            if sleep:
                if stop_event is not None:
                    if stop_event.wait(sleep):
                        return
                else:
                    time.sleep(sleep)
