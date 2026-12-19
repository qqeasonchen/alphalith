"""Telegram Bot 边界与错误路径补测：HTTP 传输 / 空消息 / 指令异常 / 长轮询退出。"""
import io
import json
import urllib.error

import pytest

import alphalith.telegram as tg
from alphalith.telegram import TelegramBot, TelegramConfig, TelegramError, TelegramPoller, handle_message


class _Resp:
    def __init__(self, body: bytes):
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(code: int, body: bytes, url: str = "https://api.telegram.org/botX/getMe"):
    return urllib.error.HTTPError(url, code, "err", {}, io.BytesIO(body))


# ─────────────────────── 默认 HTTP 传输 _http_json ───────────────────────
def test_http_json_success(monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=20):
        seen["url"] = req.full_url
        seen["method"] = req.get_method()
        seen["payload"] = json.loads(req.data.decode("utf-8"))
        seen["timeout"] = timeout
        seen["ctype"] = req.get_header("Content-type")
        return _Resp(b'{"ok": true, "result": {"id": 1}}')

    monkeypatch.setattr(tg.urllib.request, "urlopen", fake_urlopen)
    out = tg._http_json("https://api.telegram.org/botX/getMe", {"a": 1}, timeout=9)
    assert out == {"ok": True, "result": {"id": 1}}
    assert seen["url"] == "https://api.telegram.org/botX/getMe"
    assert seen["method"] == "POST"
    assert seen["payload"] == {"a": 1}
    assert seen["timeout"] == 9
    assert "application/json" in seen["ctype"]


def test_http_json_http_error_with_json_body_returned(monkeypatch):
    def fake_urlopen(req, timeout=20):
        raise _http_error(400, b'{"ok": false, "description": "bad request"}')

    monkeypatch.setattr(tg.urllib.request, "urlopen", fake_urlopen)
    assert tg._http_json("https://api.telegram.org/botX/x", {}) == {
        "ok": False, "description": "bad request",
    }


def test_http_json_http_error_non_json_raises(monkeypatch):
    def fake_urlopen(req, timeout=20):
        raise _http_error(500, b"<html>oops</html>")

    monkeypatch.setattr(tg.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(TelegramError, match="HTTP 500") as ei:
        tg._http_json("https://api.telegram.org/botX/x", {})
    assert "oops" in str(ei.value)


def test_http_json_network_error(monkeypatch):
    def fake_urlopen(req, timeout=20):
        raise urllib.error.URLError("dns fail")

    monkeypatch.setattr(tg.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(TelegramError, match="网络错误"):
        tg._http_json("https://api.telegram.org/botX/x", {})


def test_http_json_invalid_json_and_non_dict(monkeypatch):
    monkeypatch.setattr(
        tg.urllib.request, "urlopen",
        lambda req, timeout=20: _Resp(b"not json at all"),
    )
    with pytest.raises(TelegramError, match="不是合法 JSON"):
        tg._http_json("https://api.telegram.org/botX/x", {})

    monkeypatch.setattr(
        tg.urllib.request, "urlopen",
        lambda req, timeout=20: _Resp(b"[1, 2]"),
    )
    with pytest.raises(TelegramError, match="Telegram 响应格式异常"):
        tg._http_json("https://api.telegram.org/botX/x", {})


# ─────────────────────── 空消息占位 ───────────────────────
def test_send_message_empty_text_placeholder():
    sent = {}

    def transport(url, payload):
        sent["url"] = url
        sent["payload"] = payload
        return {"ok": True, "result": {"message_id": 1}}

    bot = TelegramBot(TelegramConfig(token="tok", chat_id="42"), transport=transport)
    bot.send_message("   ")
    assert sent["payload"]["text"] == "（空消息）"
    assert sent["payload"]["chat_id"] == "42"
    assert sent["payload"]["disable_web_page_preview"] is True
    assert sent["url"].endswith("/bottok/sendMessage")


# ─────────────────────── 指令处理兜底 ───────────────────────
def test_backtest_command_generic_exception(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("bt boom")

    monkeypatch.setattr(tg, "run_backtest", boom)
    reply = handle_message("/backtest 600519 ma_cross")
    assert reply.startswith("❌ 回测失败")
    assert "RuntimeError" in reply and "bt boom" in reply


# ─────────────────────── 长轮询边界 ───────────────────────
def test_poller_skips_non_dict_updates():
    class _Bot:
        def __init__(self):
            self.sent = []

        def get_updates(self, offset=None, timeout=0):
            return [
                "junk",
                123,
                {"update_id": 5, "message": {"chat": {"id": 7}, "text": "/help"}},
            ]

        def send_message(self, text, chat_id=None, **kw):
            self.sent.append((chat_id, text))
            return {}

    bot = _Bot()
    poller = TelegramPoller(bot)
    assert poller.poll_once() == 1
    assert poller.offset == 6
    assert [c for c, _ in bot.sent] == ["7"]


class _Stop(Exception):
    pass


def _patch_sleep(monkeypatch, recorded):
    def fake_sleep(sec):
        recorded.append(sec)
        raise _Stop()

    monkeypatch.setattr(tg.time, "sleep", fake_sleep)


def test_poller_forever_error_backoff_without_stop_event(monkeypatch):
    recorded = []
    _patch_sleep(monkeypatch, recorded)

    class _FailBot:
        def get_updates(self, offset=None, timeout=0):
            raise TelegramError("temporary down")

    poller = TelegramPoller(_FailBot(), error_backoff=3.0)
    with pytest.raises(_Stop):
        poller.poll_forever(timeout=0, stop_event=None, sleep=0)
    assert recorded == [3.0]
    assert "temporary down" in poller.last_error


def test_poller_forever_sleep_without_stop_event(monkeypatch):
    recorded = []
    _patch_sleep(monkeypatch, recorded)

    class _Bot:
        def get_updates(self, offset=None, timeout=0):
            return []

    poller = TelegramPoller(_Bot())
    with pytest.raises(_Stop):
        poller.poll_forever(timeout=0, stop_event=None, sleep=1.5)
    assert recorded == [1.5]


def test_poller_forever_stop_event_interrupts_sleep():
    class _Bot:
        def get_updates(self, offset=None, timeout=0):
            return []

    class _StopEvent:
        def __init__(self):
            self.waited = []

        def is_set(self):
            return False

        def wait(self, timeout):
            self.waited.append(timeout)
            return True

    ev = _StopEvent()
    poller = TelegramPoller(_Bot())
    poller.poll_forever(timeout=0, stop_event=ev, sleep=1.0)
    assert ev.waited == [1.0]
