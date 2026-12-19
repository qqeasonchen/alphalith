"""CLI v0.6 / v0.7 子命令接线测试：webhook / telegram / lark / feishu / gui。

全部通过替换模块里的网络入口类/函数，验证参数解析、配置构造、成功/失败返回码与输出，
并覆盖 compare 异常、analyze-batch 通用异常、gui 两种退出路径。
"""
from __future__ import annotations

import types

import pytest

from alphalith import cli
import alphalith.gui as gui_mod
import alphalith.lark as lark_mod
import alphalith.telegram as telegram_mod
import alphalith.webhook as webhook_mod
from alphalith.lark import LarkError
from alphalith.telegram import TelegramError


@pytest.fixture(autouse=True)
def _clean_bot_env(monkeypatch):
    for k in (
        "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID",
        "LARK_APP_ID", "LARK_APP_SECRET", "LARK_RECEIVE_ID", "LARK_DOMAIN",
        "FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_RECEIVE_ID", "FEISHU_DOMAIN",
        "TRADINGVIEW_WEBHOOK_SECRET",
    ):
        monkeypatch.delenv(k, raising=False)
    yield


def _raise_keyboard_interrupt(_s=None):
    raise KeyboardInterrupt


# ══════════════════ gui ══════════════════


def test_cli_gui_normal_exit(monkeypatch, capsys):
    class FakeThread:
        def is_alive(self):
            return False

        def join(self, timeout=None):
            raise AssertionError("不应进入 join")

    called = {}

    def fake_start(port=8888, open_browser=True):
        called.update(port=port, open_browser=open_browser)
        return types.SimpleNamespace(), FakeThread()

    monkeypatch.setattr(gui_mod, "start_gui", fake_start)
    rc = cli.main(["gui", "--port", "9001", "--no-browser"])
    assert rc == 0
    assert called == {"port": 9001, "open_browser": False}


def test_cli_gui_keyboard_interrupt_shuts_down(monkeypatch, capsys):
    class FakeThread:
        def is_alive(self):
            return True

        def join(self, timeout=None):
            raise KeyboardInterrupt

    server = types.SimpleNamespace(shutdown=lambda: called.append("shutdown"))
    called = []

    monkeypatch.setattr(gui_mod, "start_gui",
                        lambda port=8888, open_browser=True: (server, FakeThread()))
    rc = cli.main(["gui"])
    assert rc == 0
    assert called == ["shutdown"]
    out = capsys.readouterr().out
    assert "收到中断信号" in out


# ══════════════════ webhook ══════════════════


def test_cli_webhook_full_wiring_and_shutdown(monkeypatch, capsys):
    captured = {}

    class FakeConfig:
        def __init__(self, **kw):
            self.__dict__.update(kw)
            captured["cfg_kw"] = kw

    events = []

    class FakeServer:
        server_address = ("127.0.0.1", 8787)

        def shutdown(self):
            events.append("shutdown")

        def server_close(self):
            events.append("server_close")

    def fake_run(cfg):
        captured["cfg"] = cfg
        return FakeServer(), object()

    monkeypatch.setattr(webhook_mod, "WebhookConfig", FakeConfig)
    monkeypatch.setattr(webhook_mod, "run_webhook_server", fake_run)
    monkeypatch.setattr("time.sleep", _raise_keyboard_interrupt)

    rc = cli.main([
        "webhook", "--host", "0.0.0.0", "--port", "9999", "--secret", "s3",
        "--depth", "deep", "--no-analyze", "--persist",
        "--telegram-token", "tg", "--telegram-chat-id", "123",
        "--lark-webhook-url", "https://open.feishu.cn/hook/x",
        "--lark-webhook-secret", "sec",
        "--lark-domain", "lark",
    ])
    assert rc == 0
    assert events == ["shutdown", "server_close"]
    kw = captured["cfg_kw"]
    assert kw["host"] == "0.0.0.0" and kw["port"] == 9999
    assert kw["secret"] == "s3" and kw["depth"] == "deep"
    assert kw["analyze"] is False and kw["persist"] is True
    assert kw["telegram_token"] == "tg" and kw["telegram_chat_id"] == "123"
    assert kw["lark_webhook_url"] == "https://open.feishu.cn/hook/x"
    assert kw["lark_webhook_secret"] == "sec"
    assert kw["lark_domain"] == "lark"
    out = capsys.readouterr().out
    assert "Alphalith Webhook 已启动：http://127.0.0.1:8787" in out
    assert "Secret 校验：开启" in out
    assert "自动分析：关闭" in out
    assert "Telegram 推送：开启" in out
    assert "Lark/飞书 推送：开启" in out
    assert "收到中断信号" in out


def test_cli_webhook_defaults_show_disabled(monkeypatch, capsys):
    class FakeConfig:
        def __init__(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)

    class FakeServer:
        server_address = ("127.0.0.1", 8787)

        def shutdown(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr(webhook_mod, "WebhookConfig", FakeConfig)
    monkeypatch.setattr(webhook_mod, "run_webhook_server",
                        lambda cfg: (FakeServer(), object()))
    monkeypatch.setattr("time.sleep", _raise_keyboard_interrupt)
    rc = cli.main(["webhook"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Secret 校验：关闭" in out
    assert "自动分析：开启 · quick" in out
    assert "Telegram 推送：关闭" in out
    assert "Lark/飞书 推送：关闭" in out


def test_cli_webhook_lark_app_mode_flag(monkeypatch, capsys):
    class FakeConfig:
        def __init__(self, **kw):
            for k, v in kw.items():
                setattr(self, k, v)

    class FakeServer:
        server_address = ("127.0.0.1", 8787)

        def shutdown(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr(webhook_mod, "WebhookConfig", FakeConfig)
    monkeypatch.setattr(webhook_mod, "run_webhook_server",
                        lambda cfg: (FakeServer(), object()))
    monkeypatch.setattr("time.sleep", _raise_keyboard_interrupt)
    rc = cli.main([
        "webhook", "--lark-app-id", "cli_1", "--lark-app-secret", "sec",
        "--lark-receive-id", "ou_1",
    ])
    assert rc == 0
    assert "Lark/飞书 推送：开启" in capsys.readouterr().out


# ══════════════════ telegram ══════════════════


class FakeTGBot:
    instances: list["FakeTGBot"] = []
    send_impl = None
    me_impl = None

    def __init__(self, cfg):
        self.cfg = cfg
        self.sent = []
        self.get_me_calls = 0
        FakeTGBot.instances.append(self)

    def send_message(self, text, chat_id=None):
        if FakeTGBot.send_impl:
            FakeTGBot.send_impl(self, text, chat_id)
        self.sent.append((text, chat_id))

    def get_me(self):
        self.get_me_calls += 1
        if FakeTGBot.me_impl:
            return FakeTGBot.me_impl(self)
        return {"username": "alphalith_bot"}


class FakePoller:
    instances: list["FakePoller"] = []
    once_impl = None
    forever_impl = None

    def __init__(self, bot, allowed_chat_ids=None):
        self.bot = bot
        self.allowed = allowed_chat_ids
        FakePoller.instances.append(self)

    def poll_once(self, timeout=0):
        if FakePoller.once_impl:
            return FakePoller.once_impl(self, timeout)
        return 0

    def poll_forever(self):
        if FakePoller.forever_impl:
            return FakePoller.forever_impl(self)
        return None


@pytest.fixture
def fake_tg(monkeypatch):
    FakeTGBot.instances = []
    FakeTGBot.send_impl = None
    FakeTGBot.me_impl = None
    FakePoller.instances = []
    FakePoller.once_impl = None
    FakePoller.forever_impl = None
    monkeypatch.setattr(telegram_mod, "TelegramBot", FakeTGBot)
    monkeypatch.setattr(telegram_mod, "TelegramPoller", FakePoller)
    return FakeTGBot, FakePoller


def test_cli_telegram_missing_token(capsys):
    rc = cli.main(["telegram"])
    assert rc == 2
    assert "缺少 Telegram Bot Token" in capsys.readouterr().out


def test_cli_telegram_test_requires_chat_id(fake_tg, capsys):
    rc = cli.main(["telegram", "--token", "tok", "--test"])
    assert rc == 2
    assert "--test 需要同时指定 --chat-id" in capsys.readouterr().out


def test_cli_telegram_test_sends_message(fake_tg, capsys):
    rc = cli.main(["telegram", "--token", "tok", "--chat-id", "123", "--test"])
    assert rc == 0
    bot = fake_tg[0].instances[-1]
    assert bot.cfg.token == "tok"
    assert len(bot.sent) == 1
    assert bot.sent[0][1] == "123"
    assert "测试消息已发送到 chat_id=123" in capsys.readouterr().out


def test_cli_telegram_test_send_failure(fake_tg, monkeypatch, capsys):
    def boom(bot, text, chat_id):
        raise TelegramError("chat not found")

    fake_tg[0].send_impl = boom
    rc = cli.main(["telegram", "--token", "tok", "--chat-id", "123", "--test"])
    assert rc == 1
    assert "发送失败：chat not found" in capsys.readouterr().out


def test_cli_telegram_once_success(fake_tg, capsys):
    fake_tg[1].once_impl = lambda self, timeout: 3
    rc = cli.main([
        "telegram", "--token", "tok", "--chat-id", "1,2, 3", "--once",
    ])
    assert rc == 0
    poller = fake_tg[1].instances[-1]
    assert poller.allowed == ["1", "2", "3"]
    assert "本轮处理并回复 3 条消息" in capsys.readouterr().out


def test_cli_telegram_once_failure(fake_tg, capsys):
    def boom(self, timeout):
        raise TelegramError("network down")

    fake_tg[1].once_impl = boom
    rc = cli.main(["telegram", "--token", "tok", "--once"])
    assert rc == 1
    assert "拉取更新失败：network down" in capsys.readouterr().out


def test_cli_telegram_poll_forever_keyboard_interrupt(fake_tg, capsys):
    def forever(self):
        raise KeyboardInterrupt

    fake_tg[1].forever_impl = forever
    rc = cli.main(["telegram", "--token", "tok"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Telegram Bot 已启动：@alphalith_bot" in out
    assert "允许的 chat id：全部（不限制）" in out
    assert "收到中断信号" in out


def test_cli_telegram_get_me_failure(fake_tg, capsys):
    def boom(self):
        raise TelegramError("unauthorized")

    fake_tg[0].me_impl = boom
    rc = cli.main(["telegram", "--token", "bad"])
    assert rc == 1
    assert "无法连接 Telegram：unauthorized" in capsys.readouterr().out


# ══════════════════ lark / feishu ══════════════════


class FakeLarkConfig:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class FakeLarkBot:
    instances: list["FakeLarkBot"] = []
    send_impl = None

    def __init__(self, cfg):
        self.cfg = cfg
        self.sent = []
        FakeLarkBot.instances.append(self)

    def send(self, text):
        if FakeLarkBot.send_impl:
            FakeLarkBot.send_impl(self, text)
        self.sent.append(text)


@pytest.fixture
def fake_lark(monkeypatch):
    FakeLarkBot.instances = []
    FakeLarkBot.send_impl = None
    monkeypatch.setattr(lark_mod, "LarkConfig", FakeLarkConfig)
    monkeypatch.setattr(lark_mod, "LarkBot", FakeLarkBot)
    return FakeLarkBot


def test_cli_lark_test_success(fake_lark, capsys):
    rc = cli.main(["lark", "--test", "--app-id", "a", "--app-secret", "b"])
    assert rc == 0
    bot = fake_lark.instances[-1]
    assert bot.cfg.domain == "lark"
    assert bot.cfg.app_id == "a" and bot.cfg.app_secret == "b"
    assert bot.cfg.receive_id == "" and bot.cfg.receive_id_type == ""
    assert len(bot.sent) == 1 and "Alphalith" in bot.sent[0]
    out = capsys.readouterr().out
    assert "测试消息已发送" in out


def test_cli_feishu_test_failure(fake_lark, capsys):
    def boom(bot, text):
        raise LarkError("invalid app")

    fake_lark.send_impl = boom
    rc = cli.main(["feishu", "--test"])
    assert rc == 1
    assert "发送失败：invalid app" in capsys.readouterr().out
    assert fake_lark.instances[-1].cfg.domain == "feishu"


def test_cli_feishu_domain_env_and_card_flag(fake_lark, capsys, monkeypatch):
    monkeypatch.setenv("LARK_DOMAIN", "lark")
    # 注意：argparse 默认值在 main() 内构造 parser 时读取，env 需在调用前设置
    rc = cli.main(["feishu", "--message", "hello", "--card", "--receive-id-type", "open_id"])
    assert rc == 0
    bot = fake_lark.instances[-1]
    assert bot.cfg.domain == "lark"  # env 覆盖命令默认
    assert bot.cfg.use_card is True
    assert bot.cfg.receive_id_type == "open_id"
    assert bot.sent == ["hello"]
    assert "消息已发送" in capsys.readouterr().out


def test_cli_lark_message_failure(fake_lark, capsys):
    def boom(bot, text):
        raise LarkError("rate limited")

    fake_lark.send_impl = boom
    rc = cli.main(["feishu", "--message", "hi"])
    assert rc == 1
    assert "发送失败：rate limited" in capsys.readouterr().out


def test_cli_lark_missing_credentials(fake_lark, capsys):
    rc = cli.main(["lark"])
    assert rc == 2
    assert "缺少 Lark/飞书应用凭证" in capsys.readouterr().out


def test_cli_lark_webhook_only_hint(fake_lark, capsys):
    rc = cli.main(["lark", "--webhook-url", "https://open.feishu.cn/hook/x"])
    assert rc == 2
    out = capsys.readouterr().out
    assert "仅配置了自定义机器人 webhook" in out
    assert "--test" in out


def test_cli_lark_event_server_start_and_shutdown(fake_lark, monkeypatch, capsys):
    events = []

    class FakeServer:
        server_address = ("127.0.0.1", 8788)

        def shutdown(self):
            events.append("shutdown")

        def server_close(self):
            events.append("server_close")

    captured = {}

    def fake_run(cfg, bot=None):
        captured["cfg"] = cfg
        captured["bot"] = bot
        return FakeServer(), object()

    monkeypatch.setattr(lark_mod, "run_lark_event_server", fake_run)
    monkeypatch.setattr("time.sleep", _raise_keyboard_interrupt)
    rc = cli.main([
        "feishu", "--app-id", "cli_1", "--app-secret", "sec",
        "--verification-token", "vt", "--encrypt-key", "ek",
        "--port", "8790",
    ])
    assert rc == 0
    assert events == ["shutdown", "server_close"]
    cfg = captured["cfg"]
    assert cfg.app_id == "cli_1" and cfg.verification_token == "vt"
    assert cfg.encrypt_key == "ek" and cfg.port == 8790
    assert captured["bot"] is fake_lark.instances[-1]
    out = capsys.readouterr().out
    assert "事件服务已启动：http://127.0.0.1:8788/lark/events" in out
    assert "Verification Token：已配置" in out
    assert "事件加密：已开启" in out
    assert "收到中断信号" in out


def test_cli_lark_event_server_without_optional_security(fake_lark, monkeypatch, capsys):
    class FakeServer:
        server_address = ("127.0.0.1", 8788)

        def shutdown(self):
            pass

        def server_close(self):
            pass

    monkeypatch.setattr(lark_mod, "run_lark_event_server",
                        lambda cfg, bot=None: (FakeServer(), object()))
    monkeypatch.setattr("time.sleep", _raise_keyboard_interrupt)
    rc = cli.main(["lark", "--app-id", "a", "--app-secret", "b"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Verification Token：未配置" in out
    assert "事件加密：未开启" in out


# ══════════════════ compare / analyze-batch 异常分支 ══════════════════


def test_cli_compare_value_error(monkeypatch, capsys):
    import alphalith.comparison as comparison

    def boom(symbols, depth="quick", persist=False):
        raise ValueError("无有效标的")

    monkeypatch.setattr(comparison, "compare", boom)
    rc = cli.main(["compare", "bad1", "bad2"])
    assert rc == 2
    assert "❌ 无有效标的" in capsys.readouterr().out


def test_cli_analyze_batch_generic_exception(monkeypatch, capsys):
    import json

    def boom(sym, depth="standard", persist=True):
        raise RuntimeError("pipeline crash")

    monkeypatch.setattr(cli, "analyze", boom)
    rc = cli.main(["analyze-batch", "600519", "000001", "--no-save", "--json"])
    assert rc == 1
    out = capsys.readouterr().out
    payload = json.loads(out[out.index("{"):])
    assert payload["ok"] == 0 and payload["fail"] == 2
    assert payload["results"][0] == {"input": "600519", "ok": False, "error": "pipeline crash"}


def test_cli_analyze_batch_generic_exception_text(monkeypatch, capsys):
    def boom(sym, depth="standard", persist=True):
        raise RuntimeError("pipeline crash")

    monkeypatch.setattr(cli, "analyze", boom)
    rc = cli.main(["analyze-batch", "600519"])
    assert rc == 1
    out = capsys.readouterr().out
    assert "❌ 600519 分析异常：pipeline crash" in out
    assert "成功 0 个，失败 1 个" in out
