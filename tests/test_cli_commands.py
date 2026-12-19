"""CLI 子命令补测：analyze/analyze-batch/backtest/history/review/dashboard/watchlist/portfolio/sentiment。"""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from alphalith import cli
from alphalith.backtest import BacktestResult, Trade, run_backtest
from alphalith.data import Bar
from alphalith.market import UnknownSymbolError


# ══════════════════ 辅助 ══════════════════
def _make_result():
    bars = []
    price = 100.0
    for i in range(60):
        price *= 1.008 if i < 25 else (0.994 if i < 40 else 1.006)
        close = round(price * (0.998 if i % 2 else 1.002), 2)
        bars.append(Bar(date=f"2026-01-{i + 1:02d}", open=close * 0.998,
                        high=close * 1.01, low=close * 0.99, close=close,
                        volume=1_000_000 + i))
    import alphalith.backtest as bt
    orig = bt.load_history
    bt.load_history = lambda symbol, days=60: bars
    try:
        return run_backtest("600519", days=60, horizon=5, strategy="ma_cross")
    finally:
        bt.load_history = orig


def test_module_entrypoint_runs():
    """python -m alphalith 走 __main__.py 入口。"""
    p = subprocess.run([sys.executable, "-m", "alphalith", "--help"],
                       capture_output=True, text=True, timeout=30)
    assert p.returncode == 0
    assert "Alphalith" in p.stdout
    assert "webhook" in p.stdout


# ══════════════════ analyze ══════════════════
def test_cli_analyze_json(offline, capsys):
    rc = cli.main(["analyze", "600519", "--depth", "quick", "--json", "--no-save"])
    out = capsys.readouterr().out
    assert rc == 0
    payload = json.loads(out)
    assert payload["symbol"] == "600519.SS"
    assert payload["action"] in ("buy", "sell", "hold")
    assert payload["market"] == "a_stock"


def test_cli_analyze_text_and_persist(offline, capsys):
    rc = cli.main(["analyze", "600519", "--depth", "quick", "--no-save"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "600519" in out
    assert "已记入决策日志" not in out

    rc = cli.main(["analyze", "600519", "--depth", "quick"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "已记入决策日志" in out


def test_cli_analyze_unknown_symbol(offline, capsys):
    rc = cli.main(["analyze", "不存在的中文公司名", "--no-save"])
    out = capsys.readouterr().out
    assert rc == 2
    assert "❌" in out


# ══════════════════ analyze-batch ══════════════════
def test_cli_analyze_batch_json(offline, capsys):
    rc = cli.main(["analyze-batch", "600519", "不存在的中文公司名",
                   "--depth", "quick", "--json", "--no-save"])
    out = capsys.readouterr().out
    assert rc == 1
    assert '"ok": 1' in out and '"fail": 1' in out
    assert "600519.SS" in out
    assert "❌ 跳过" in out


def test_cli_analyze_batch_text(offline, capsys):
    rc = cli.main(["analyze-batch", "600519", "--depth", "quick", "--no-save"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "批量完成：成功 1 个，失败 0 个，共 1 个" in out
    assert "已记入决策日志" not in out

    rc = cli.main(["analyze-batch", "600519", "--depth", "quick"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "决策日志：" in out


# ══════════════════ backtest ══════════════════
@pytest.fixture
def real_bt(monkeypatch):
    r = _make_result()

    def fake_run(symbol, days=90, horizon=5, decide_fn=None, strategy="ma_cross"):
        from dataclasses import replace
        return replace(r, strategy=strategy)

    monkeypatch.setattr(cli, "run_backtest", fake_run)
    return r


def test_cli_backtest_json_and_text(real_bt, capsys):
    rc = cli.main(["backtest", "600519", "--json"])
    out = capsys.readouterr().out
    assert rc == 0
    payload = json.loads(out)
    assert payload["symbol"] == "600519.SS"

    rc = cli.main(["backtest", "600519"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "600519.SS" in out and "回测" in out


def test_cli_backtest_unknown_symbol(monkeypatch, capsys):
    def boom(*a, **k):
        raise UnknownSymbolError("bad symbol")
    monkeypatch.setattr(cli, "run_backtest", boom)
    rc = cli.main(["backtest", "???", "--json"])
    assert rc == 2
    assert "❌ bad symbol" in capsys.readouterr().out


def test_cli_backtest_html_and_compare(real_bt, tmp_path, monkeypatch, capsys):
    p1 = tmp_path / "single.html"
    rc = cli.main(["backtest", "600519", "--html", str(p1)])
    out = capsys.readouterr().out
    assert rc == 0 and p1.exists()
    assert "HTML 报告已生成" in out
    assert "<!doctype html>" in p1.read_text(encoding="utf-8")

    p2 = tmp_path / "compare.html"
    rc = cli.main(["backtest", "600519", "--html", str(p2),
                   "--strategy", "ma_cross", "--compare", "rsi"])
    out = capsys.readouterr().out
    assert rc == 0 and p2.exists()
    assert "策略对比 HTML 报告已生成" in out
    text = p2.read_text(encoding="utf-8")
    assert "ma_cross" in text and "rsi" in text

    # llm 策略触发评语生成（LLM 不可用 → 输出失败提示）
    monkeypatch.setattr("alphalith.llm.get_llm",
                        lambda: (_ for _ in ()).throw(RuntimeError("no llm")))
    p3 = tmp_path / "compare_llm.html"
    rc = cli.main(["backtest", "600519", "--html", str(p3),
                   "--strategy", "llm", "--compare", "rsi"])
    out = capsys.readouterr().out
    assert rc == 0 and p3.exists()
    assert "🤖 LLM 评语" in out
    assert "LLM 评语生成失败" in p3.read_text(encoding="utf-8")


def test_cli_backtest_compare_second_strategy_fails(real_bt, tmp_path, monkeypatch, capsys):
    calls = {"n": 0}

    def fake_run(symbol, **kwargs):
        calls["n"] += 1
        if kwargs.get("strategy") == "rsi" and calls["n"] > 1:
            raise RuntimeError("rsi boom")
        return real_bt

    monkeypatch.setattr(cli, "run_backtest", fake_run)
    rc = cli.main(["backtest", "600519", "--html", str(tmp_path / "x.html"),
                   "--strategy", "ma_cross", "--compare", "rsi"])
    out = capsys.readouterr().out
    assert rc == 1
    assert "对比策略 rsi 执行失败" in out


def test_generate_llm_review(real_bt, monkeypatch):
    class FakeLLM:
        def chat(self, prompt, system=""):
            return "策略 A 更优" + "。" * 600

    monkeypatch.setattr("alphalith.llm.get_llm", lambda: FakeLLM())
    review = cli._generate_llm_review(real_bt, real_bt)
    assert review.startswith("策略 A 更优")
    assert len(review) == 500  # 截断 500 字

    monkeypatch.setattr("alphalith.llm.get_llm",
                        lambda: (_ for _ in ()).throw(RuntimeError("down")))
    assert "LLM 评语生成失败" in cli._generate_llm_review(real_bt, real_bt)


# ══════════════════ history / review ══════════════════
def test_cli_history_empty_and_with_rows(offline, capsys):
    rc = cli.main(["history"])
    assert rc == 0
    assert "决策日志为空" in capsys.readouterr().out

    cli.main(["analyze", "600519", "--depth", "quick", "--no-save"])  # 不落库
    capsys.readouterr()
    rc = cli.main(["history"])
    assert rc == 0 and "决策日志为空" in capsys.readouterr().out

    cli.main(["analyze", "600519", "--depth", "quick"])
    capsys.readouterr()
    rc = cli.main(["history", "--limit", "5"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "600519.SS" in out and "决策日志（共" in out


def test_cli_review(offline, capsys, monkeypatch):
    cli.main(["analyze", "600519", "--depth", "quick"])
    capsys.readouterr()

    rc = cli.main(["review"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "决策复盘" in out and "总数：1" in out

    rc = cli.main(["review", "--json"])
    data = json.loads(capsys.readouterr().out)
    assert rc == 0 and data["total"] == 1

    monkeypatch.setattr(cli.journal, "review", lambda symbol=None: {"error": "db gone"})
    rc = cli.main(["review"])
    assert rc == 1
    assert "复盘失败：db gone" in capsys.readouterr().out
    rc = cli.main(["review", "--json"])
    assert rc == 0 and "error" in json.loads(capsys.readouterr().out)


# ══════════════════ dashboard ══════════════════
def test_cli_dashboard(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("alphalith.dashboard.render_dashboard",
                        lambda cfg: f"<html>{','.join(cfg.symbols)}</html>")
    out_file = tmp_path / "dash.html"
    rc = cli.main(["dashboard", "--symbols", "600519, NVDA", "--output", str(out_file)])
    out = capsys.readouterr().out
    assert rc == 0 and out_file.exists()
    assert out_file.read_text(encoding="utf-8") == "<html>600519,NVDA</html>"
    assert "Dashboard 已生成" in out
    assert "600519, NVDA" in out


# ══════════════════ watchlist ══════════════════
def test_cli_watchlist_empty(capsys):
    rc = cli.main(["watchlist", "list"])
    assert rc == 0 and "暂无自选列表" in capsys.readouterr().out
    rc = cli.main(["watchlist", "add", "--symbol", "600519"])
    assert rc == 1 and "请先 create" in capsys.readouterr().out
    rc = cli.main(["watchlist", "remove", "--symbol", "600519"])
    assert rc == 1 and "暂无列表" in capsys.readouterr().out
    rc = cli.main(["watchlist", "delete"])
    assert rc == 1 and "暂无列表" in capsys.readouterr().out


def test_cli_watchlist_flow(capsys):
    rc = cli.main(["watchlist", "create"])
    assert rc == 1 and "--name 必填" in capsys.readouterr().out

    rc = cli.main(["watchlist", "create", "--name", "核心"])
    assert rc == 0 and "列表已创建: 核心 (id=1)" in capsys.readouterr().out

    rc = cli.main(["watchlist", "add"])
    assert rc == 1 and "--symbol 必填" in capsys.readouterr().out

    rc = cli.main(["watchlist", "add", "--symbol", "600519", "--notes", "底仓"])
    assert rc == 0 and "600519 已加入列表 1" in capsys.readouterr().out

    rc = cli.main(["watchlist", "list"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "核心 (id=1, 1 个标的)" in out
    assert "600519" in out and "底仓" in out

    # 空列表展示
    cli.main(["watchlist", "create", "--name", "空列表"])
    capsys.readouterr()
    rc = cli.main(["watchlist", "list"])
    out = capsys.readouterr().out
    assert "（空）" in out

    rc = cli.main(["watchlist", "remove"])
    assert rc == 1 and "--symbol 必填" in capsys.readouterr().out

    rc = cli.main(["watchlist", "remove", "--symbol", "600519"])
    assert rc == 0 and "600519 已从列表 1 移除" in capsys.readouterr().out

    rc = cli.main(["watchlist", "delete", "--list-id", "2"])
    assert rc == 0 and "列表 2 已删除" in capsys.readouterr().out
    rc = cli.main(["watchlist", "delete"])
    assert rc == 0 and "列表 1 已删除" in capsys.readouterr().out


# ══════════════════ portfolio ══════════════════
def test_cli_portfolio(offline, capsys):
    rc = cli.main(["portfolio", "list"])
    assert rc == 0 and "暂无持仓记录" in capsys.readouterr().out

    rc = cli.main(["portfolio", "add"])
    assert rc == 1 and "--symbol 和 --entry-price 必填" in capsys.readouterr().out

    rc = cli.main(["portfolio", "add", "--symbol", "600519",
                   "--entry-price", "100", "--quantity", "10", "--entry-date", "2026-01-02"])
    assert rc == 0 and "持仓已添加" in capsys.readouterr().out

    rc = cli.main(["portfolio", "list"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "持仓汇总：1 只" in out and "600519" in out
    assert "总成本: ¥1,000.00" in out

    rc = cli.main(["portfolio", "summary"])
    assert rc == 0 and "持仓汇总：1 只" in capsys.readouterr().out

    rc = cli.main(["portfolio", "remove"])
    assert rc == 1 and "--id 必填" in capsys.readouterr().out

    rc = cli.main(["portfolio", "remove", "--id", "1"])
    assert rc == 0 and "持仓 id=1 已删除" in capsys.readouterr().out
    rc = cli.main(["portfolio", "list"])
    assert "暂无持仓记录" in capsys.readouterr().out


# ══════════════════ sentiment ══════════════════
def test_cli_sentiment(monkeypatch, capsys):
    from alphalith.sentiment import SentimentItem, SentimentReport

    def fake_analyze(symbol):
        return SentimentReport(
            symbol=symbol, name="贵州茅台", overall_sentiment="bullish",
            overall_score=76, confidence=0.8, summary="业绩预增，情绪偏多",
            data_source="LLM分析", headlines=[
                SentimentItem(title="业绩预增公告", sentiment="bullish", score=80, source="eastmoney"),
                SentimentItem(title="正常公告", sentiment="neutral", score=50, source="sina"),
                SentimentItem(title="风险提示", sentiment="bearish", score=20, source="sina"),
            ],
        )

    monkeypatch.setattr("alphalith.sentiment.analyze", fake_analyze)
    rc = cli.main(["sentiment", "600519"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "舆情分析: 贵州茅台" in out
    assert "🐂 偏多" in out and "指数: 76/100" in out and "置信: 80%" in out
    assert "业绩预增公告" in out and "🟢" in out and "🟡" in out and "🔴" in out

    monkeypatch.setattr("alphalith.sentiment.analyze",
                        lambda s: (_ for _ in ()).throw(RuntimeError("boom")))
    rc = cli.main(["sentiment", "600519"])
    assert rc == 1
    assert "舆情分析失败: boom" in capsys.readouterr().out
