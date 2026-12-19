"""v0.6 Telegram Bot 离线测试：API 客户端 / 格式化 / 指令路由 / 轮询 / CLI。"""
import threading

import pytest

import alphalith.telegram as tg
from alphalith.backtest import BacktestResult
from alphalith.comparison import CompareResult, CompareRow
from alphalith.market import Market, UnknownSymbolError
from alphalith.schema import Decision, FeeBreakdown
from alphalith.telegram import (
    HELP_TEXT,
    TelegramBot,
    TelegramConfig,
    TelegramError,
    TelegramPoller,
    format_compare,
    format_decision,
    handle_message,
    parse_command,
)


# ─────────────────────── 格式化 ───────────────────────
def _decision():
    return Decision(
        symbol="600519.SS", market=Market.A_STOCK, currency="CNY",
        action="buy", confidence=0.78,
        entry_price=1500.0, stop_loss=1455.0, take_profit=1590.0,
        suggested_shares=100, reasoning="基本面稳健，技术面金叉",
        fees=FeeBreakdown(total=6.5, breakeven_pct=0.004),
        extra={"signal_score_total": 0.42},
    )


def _compare_result():
    return CompareResult(
        rows=[
            CompareRow(
                input_symbol="600519", symbol="600519.SS", market="a_stock",
                currency="CNY", action="buy", confidence=0.8,
                entry_price=1500.0, stop_loss=1455.0, take_profit=1590.0,
                risk_reward=2.0, composite_score=0.82, signal_score=0.42, rank=1,
            ),
            CompareRow(
                input_symbol="NVDA", symbol="NASDAQ:NVDA", market="us_stock",
                currency="USD", action="sell", confidence=0.7,
                entry_price=145.0, stop_loss=150.0, take_profit=135.0,
                risk_reward=2.0, composite_score=-0.75, rank=2,
            ),
        ],
        errors=[{"input": "BAD", "error": "unknown"}],
        depth="quick",
        winner="600519.SS",
    )


def test_format_decision():
    text = format_decision(_decision())
    assert "600519.SS" in text
    assert "决策：买入" in text and "78%" in text
    assert "¥1,500.00" in text and "¥1,455.00" in text
    assert "-3.0%" in text and "+6.0%" in text
    assert "100 股" in text
    assert "交易成本" in text
    assert "资金流信号评分：+0.42" in text
    assert "基本面稳健" in text
    assert "Sealed in the Bedrock" in text


def test_format_decision_minimal():
    d = Decision(
        symbol="NASDAQ:NVDA", market=Market.US_STOCK, currency="USD",
        action="hold", confidence=0.3,
    )
    text = format_decision(d)
    assert "持有" in text and "30%" in text
    assert "入场" not in text and "建议仓位" not in text


def test_format_compare():
    text = format_compare(_compare_result())
    assert "跨市场对比" in text
    assert "1. 600519.SS · 买入 80%" in text
    assert "2. NASDAQ:NVDA · 卖出 70%" in text
    assert "相对最优：600519.SS" in text
    assert "未参与对比：BAD" in text


def test_format_compare_all_failed():
    res = CompareResult(rows=[], errors=[{"input": "BAD", "error": "x"}], winner=None)
    text = format_compare(res)
    assert "没有成功分析的标的" in text and "BAD" in text


# ─────────────────────── API 客户端 ───────────────────────
class _FakeTransport:
    def __init__(self, responder=None):
        self.calls = []
        self.responder = responder or (lambda url, payload: {"ok": True, "result": {}})

    def __call__(self, url, payload):
        self.calls.append((url, payload))
        return self.responder(url, payload)


def test_send_message_request_shape():
    tr = _FakeTransport(lambda url, payload: {"ok": True, "result": {"message_id": 1}})
    bot = TelegramBot(TelegramConfig(token="T0KEN", chat_id="12345"), transport=tr)
    out = bot.send_message("hello")
    assert out["message_id"] == 1
    url, payload = tr.calls[0]
    assert url == "https://api.telegram.org/botT0KEN/sendMessage"
    assert payload["chat_id"] == "12345"
    assert payload["text"] == "hello"
    assert payload["disable_web_page_preview"] is True

    bot.send_message("hi", chat_id="999", parse_mode=None)
    assert tr.calls[1][1]["chat_id"] == "999"


def test_send_message_truncates_long_text():
    tr = _FakeTransport()
    bot = TelegramBot(TelegramConfig(token="T", chat_id="1"), transport=tr)
    bot.send_message("x" * 5000)
    sent = tr.calls[0][1]["text"]
    assert len(sent) <= 4000 and sent.endswith("…")


def test_send_message_requires_chat_id_and_token():
    bot = TelegramBot(TelegramConfig(token="T", chat_id=""), transport=_FakeTransport())
    with pytest.raises(TelegramError):
        bot.send_message("hi")
    bot2 = TelegramBot(TelegramConfig(token="", chat_id="1"), transport=_FakeTransport())
    with pytest.raises(TelegramError):
        bot2.send_message("hi")


def test_api_error_raises():
    tr = _FakeTransport(lambda url, payload: {"ok": False, "description": "Bad Request: chat not found"})
    bot = TelegramBot(TelegramConfig(token="T", chat_id="1"), transport=tr)
    with pytest.raises(TelegramError) as ei:
        bot.send_message("hi")
    assert "chat not found" in str(ei.value)


def test_get_updates_and_get_me():
    def responder(url, payload):
        if url.endswith("/getMe"):
            return {"ok": True, "result": {"username": "alphalith_bot", "id": 42}}
        if url.endswith("/getUpdates"):
            return {"ok": True, "result": [{"update_id": 1}]}
        return {"ok": False}

    tr = _FakeTransport(responder)
    bot = TelegramBot(TelegramConfig(token="T", chat_id="1"), transport=tr)
    assert bot.get_me()["username"] == "alphalith_bot"
    updates = bot.get_updates(offset=5, timeout=10)
    assert updates == [{"update_id": 1}]
    url, payload = tr.calls[-1]
    assert url.endswith("/botT/getUpdates")
    assert payload["offset"] == 5 and payload["timeout"] == 10


def test_config_from_env(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "tok")
    monkeypatch.setenv("TELEGRAM_CHAT_ID", "999")
    monkeypatch.setenv("TELEGRAM_API_BASE", "http://127.0.0.1:9999/")
    cfg = TelegramConfig.from_env()
    assert cfg.token == "tok" and cfg.chat_id == "999"
    assert cfg.api_base == "http://127.0.0.1:9999"


# ─────────────────────── 指令路由 ───────────────────────
def test_parse_command():
    assert parse_command("/analyze 600519 quick") == ("analyze", ["600519", "quick"])
    assert parse_command("/help@alphalith_bot") == ("help", [])
    assert parse_command("  /compare A B  ") == ("compare", ["A", "B"])
    assert parse_command("hello") == ("", [])
    assert parse_command("") == ("", [])


def test_help_and_id_and_unknown():
    assert handle_message("/help") == HELP_TEXT
    assert handle_message("/start") == HELP_TEXT
    assert "12345" in handle_message("/id", chat_id="12345")
    assert "未知指令" in handle_message("/foo")
    assert "/help" in handle_message("随便聊聊")


def test_analyze_command(monkeypatch):
    called = {}

    def fake_analyze(symbol, depth="standard", persist=True):
        called.update(symbol=symbol, depth=depth, persist=persist)
        return _decision()

    monkeypatch.setattr(tg, "analyze", fake_analyze)
    reply = handle_message("/analyze 600519 quick")
    assert called == {"symbol": "600519", "depth": "quick", "persist": False}
    assert "投研决策（quick）" in reply and "买入" in reply

    # 默认深度 quick
    handle_message("/analyze 600519")
    assert called["depth"] == "quick"


def test_analyze_command_errors(monkeypatch):
    assert "用法" in handle_message("/analyze")
    assert "不支持的深度" in handle_message("/analyze 600519 ultra")

    def boom(symbol, depth="quick", persist=False):
        raise UnknownSymbolError("无法识别中文标的")

    monkeypatch.setattr(tg, "analyze", boom)
    assert "❌" in handle_message("/analyze 火星公司")

    def boom2(symbol, depth="quick", persist=False):
        raise RuntimeError("network down")

    monkeypatch.setattr(tg, "analyze", boom2)
    r = handle_message("/analyze 600519")
    assert "分析失败" in r and "network down" in r


def test_compare_command(monkeypatch):
    called = {}

    def fake_compare(symbols, depth="quick", persist=False):
        called.update(symbols=list(symbols), depth=depth, persist=persist)
        return _compare_result()

    monkeypatch.setattr(tg, "compare", fake_compare)
    reply = handle_message("/compare 600519 0700.HK NVDA")
    assert called["symbols"] == ["600519", "0700.HK", "NVDA"]
    assert called["depth"] == "quick"
    assert "相对最优：600519.SS" in reply
    assert "用法" in handle_message("/compare")


def test_compare_command_error(monkeypatch):
    def boom(*a, **k):
        raise ValueError("bad")

    monkeypatch.setattr(tg, "compare", boom)
    assert "对比失败" in handle_message("/compare 600519")


def test_backtest_command(monkeypatch):
    called = {}

    def fake_backtest(symbol, strategy="ma_cross", **k):
        called.update(symbol=symbol, strategy=strategy)
        return BacktestResult(
            symbol="600519.SS", market="a_stock", bars=0,
            horizon=5, strategy=strategy,
        )

    monkeypatch.setattr(tg, "run_backtest", fake_backtest)
    reply = handle_message("/backtest 600519 rsi")
    assert called == {"symbol": "600519", "strategy": "rsi"}
    assert "未拉到" in reply

    assert "用法" in handle_message("/backtest")
    err = handle_message("/backtest 600519 nope")
    assert "不支持的策略" in err and "ma_cross" in err


def test_backtest_command_errors(monkeypatch):
    def boom(*a, **k):
        raise UnknownSymbolError("bad symbol")

    monkeypatch.setattr(tg, "run_backtest", boom)
    assert "❌" in handle_message("/backtest 火星")


# ─────────────────────── 轮询器 ───────────────────────
class _FakeBot:
    def __init__(self, updates):
        self.updates = updates
        self.sent = []

    def get_updates(self, offset=None, timeout=0):
        return list(self.updates)

    def send_message(self, text, chat_id=None, **extra):
        self.sent.append((chat_id, text))
        return {"message_id": len(self.sent)}


def test_poller_poll_once_filters_and_advances_offset():
    updates = [
        {"update_id": 10, "message": {"chat": {"id": 111}, "text": "/help"}},
        {"update_id": 11, "message": {"chat": {"id": 222}, "text": "/help"}},
        {"update_id": 12, "message": {"chat": {"id": 111}, "text": ""}},
        {"update_id": 13, "message": {"chat": {"id": 111}, "text": "/id"}},
    ]
    bot = _FakeBot(updates)
    poller = TelegramPoller(bot, allowed_chat_ids=["111"])
    n = poller.poll_once()
    assert n == 2
    assert poller.offset == 14
    assert [s[0] for s in bot.sent] == ["111", "111"]
    assert bot.sent[0][1] == HELP_TEXT
    assert "111" in bot.sent[1][1]


def test_poller_handler_exception_replied():
    bot = _FakeBot([
        {"update_id": 1, "message": {"chat": {"id": 1}, "text": "/analyze X"}},
    ])

    def bad_handler(text, chat_id):
        raise RuntimeError("handler boom")

    poller = TelegramPoller(bot, handler=bad_handler)
    assert poller.poll_once() == 1
    assert "处理异常" in bot.sent[0][1]


def test_poller_send_failure_recorded():
    class _SendFailBot(_FakeBot):
        def send_message(self, *a, **k):
            raise TelegramError("network down")

    bot = _SendFailBot([
        {"update_id": 1, "message": {"chat": {"id": 1}, "text": "/help"}},
    ])
    poller = TelegramPoller(bot)
    assert poller.poll_once() == 0
    assert "network down" in poller.last_error


def test_poller_forever_stops_on_event():
    stop = threading.Event()

    class _StoppingBot(_FakeBot):
        def get_updates(self, offset=None, timeout=0):
            stop.set()
            return []

    poller = TelegramPoller(_StoppingBot([]), error_backoff=0.01)
    poller.poll_forever(timeout=0, stop_event=stop, sleep=0)
    assert stop.is_set()


def test_poller_forever_survives_errors():
    stop = threading.Event()
    calls = {"n": 0}

    class _FlakyBot(_FakeBot):
        def get_updates(self, offset=None, timeout=0):
            calls["n"] += 1
            if calls["n"] >= 2:
                stop.set()
            raise TelegramError("temporary")

    poller = TelegramPoller(_FlakyBot([]), error_backoff=0.01)
    poller.poll_forever(timeout=0, stop_event=stop, sleep=0)
    assert calls["n"] >= 2
    assert "temporary" in poller.last_error


# ─────────────────────── CLI ───────────────────────
def test_cli_telegram_requires_token(monkeypatch, capsys):
    from alphalith.cli import main

    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    rc = main(["telegram"])
    assert rc == 2
    assert "缺少 Telegram Bot Token" in capsys.readouterr().out


def test_cli_telegram_test_requires_chat_id(capsys):
    from alphalith.cli import main

    rc = main(["telegram", "--token", "T", "--test"])
    assert rc == 2
    assert "--chat-id" in capsys.readouterr().out


def test_cli_telegram_test_success(monkeypatch, capsys):
    from alphalith.cli import main

    sent = {}
    monkeypatch.setattr(
        tg.TelegramBot, "send_message",
        lambda self, text, chat_id=None, **k: sent.update(chat_id=chat_id, text=text) or {},
    )
    rc = main(["telegram", "--token", "T", "--chat-id", "123", "--test"])
    assert rc == 0
    assert sent["chat_id"] == "123"
    assert "已连接" in sent["text"]
    assert "测试消息已发送" in capsys.readouterr().out


def test_cli_telegram_test_failure(monkeypatch, capsys):
    from alphalith.cli import main

    def boom(self, *a, **k):
        raise TelegramError("unauthorized")

    monkeypatch.setattr(tg.TelegramBot, "send_message", boom)
    rc = main(["telegram", "--token", "T", "--chat-id", "123", "--test"])
    assert rc == 1
    assert "unauthorized" in capsys.readouterr().out


def test_cli_telegram_once(monkeypatch, capsys):
    from alphalith.cli import main

    monkeypatch.setattr(
        tg.TelegramBot, "get_updates", lambda self, offset=None, timeout=0: [],
    )
    rc = main(["telegram", "--token", "T", "--once"])
    assert rc == 0
    assert "0 条" in capsys.readouterr().out
