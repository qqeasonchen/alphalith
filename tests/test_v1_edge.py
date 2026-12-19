"""v0.8/v1.0 边界分支补充测试（marketplace / trading / docs_site）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from alphalith import docs_site as ds
from alphalith import marketplace as mk
from alphalith import trading as tr
from alphalith.data import Bar


class FakeResp:
    def __init__(self, payload):
        self._body = payload if isinstance(payload, (str, bytes)) else json.dumps(payload).encode("utf-8")

    def read(self):
        return self._body if isinstance(self._body, bytes) else self._body.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _bar(d="2026-01-01", o=1.0, h=1.0, l=1.0, c=1.0, v=1.0):
    return Bar(d, o, h, l, c, v)


def test_marketplace_manifest_and_validation_edges():
    m = mk.StrategyManifest.from_dict({
        "id": "aa", "name": "n", "rules": {"buy": True},
        "tags": 123, "market": {"a": 1},
    })
    assert m.tags == [] and m.market == ["a_stock", "hk_stock", "us_stock"]
    mm = mk.StrategyManifest(id="bb", name="x", kind="rule", rules={"buy": True})
    object.__setattr__(mm, "name", "")
    with pytest.raises(mk.MarketplaceError) as ei:
        mm.validate()
    assert "缺少 name" in str(ei.value)


def test_marketplace_indicator_and_dsl_edges():
    bars = [_bar()]
    # period <= 0 的早退
    assert mk.indicator_series(bars, "ema", period=0) == [None]
    assert mk.indicator_series(bars, "boll_upper", period=0) == [None]
    assert mk.indicator_series(bars, "vol_ratio", period=0) == [None]
    assert mk.indicator_series(bars, "pct_change", period=0) == [None]
    assert mk.indicator_series(bars, "high_n", period=0) == [None]
    assert mk.indicator_series(bars, "zscore", period=0) == [None]
    # 零成交量 / 零基准价 → None
    zero = [_bar(c=0.0, v=0.0), _bar(c=0.0, v=0.0)]
    assert mk.indicator_series(zero, "vol_ratio", period=1)[1] is None
    assert mk.indicator_series(zero, "pct_change", period=1)[1] is None

    # 参数解析边界
    assert mk._resolve_num("fast", {"fast": 3}, 9) == 3.0
    assert mk._resolve_num("abc", {}, 9) == 9
    assert mk._resolve_num({"param": "missing"}, {}, 7) == 7
    assert mk._resolve_num(True, {}, 5) == 5
    assert mk._int_arg(None, {}, 4) == 4
    assert mk._int_arg(-1, {}, 4) == 4

    ctx = mk._EvalCtx(bars, {"entry": 1.0})
    assert mk._eval_cond({}, ctx, 0) is False
    assert mk._eval_cond({"all": "notlist"}, ctx, 0) is False
    assert mk._eval_cond({"any": "notlist"}, ctx, 0) is False
    assert mk._eval_cond({"left": 1, "op": ">", "right": {"weird": 1}}, ctx, 0) is False
    assert mk._eval_cond({"left": 1, "op": "between", "low": 0}, ctx, 0) is False
    assert mk._eval_cond({"left": "missing_key", "op": ">", "right": 1}, ctx, 0) is False
    assert mk._eval_cond({"left": {"param": "missing"}, "op": ">", "right": 1}, ctx, 0) is False
    assert mk._compare(1, "?", 2) is False
    # 字符串参数名直接引用作为右值
    cond = {"left": {"price": "close"}, "op": "==", "right": "entry"}
    assert mk.eval_condition(cond, bars, {"entry": 1.0}) is True
    assert ctx.value(["not", "expr"], 0) is None


def test_marketplace_plugin_runtime_and_build_decide_edges():
    # 运行时 decide 被删除 → 缺少 decide(bars)
    code = 'def decide(bars):\n    return ("hold", 0.5, "")\ndel decide\n'
    m = mk.StrategyManifest.from_dict({"id": "gone", "name": "gone", "kind": "plugin", "code": code})
    act, _, reason = mk.build_decide_fn(m)([])
    assert act == "hold" and "缺少 decide" in reason

    # builtin manifest 走 STRATEGIES
    mb = mk.get_manifest("rsi")
    out = mk.build_decide_fn(mb)([_bar()])
    assert out[0] == "hold"

    # 直接构造未知 kind（绕过校验）
    weird = mk.StrategyManifest(id="weird_kind", name="w", kind="weird")
    assert mk.build_decide_fn(weird)([]) == ("hold", 0.5, "未知策略类型")


def test_marketplace_ratings_and_cache_corruption():
    # ratings.json 是数组 / 非法 entries
    Path(mk._ratings_path()).parent.mkdir(parents=True, exist_ok=True)
    Path(mk._ratings_path()).write_text("[]", encoding="utf-8")
    s = mk.rate("macd", 4, "ok")
    assert s["count"] == 1 and s["average"] == 4.0

    Path(mk._ratings_path()).write_text(json.dumps({"macd": [{"stars": 0}]}), encoding="utf-8")
    assert mk.rating_summary("macd")["count"] == 0
    Path(mk._ratings_path()).write_text(json.dumps({"macd": "bad"}), encoding="utf-8")
    assert mk.rating_summary("macd") == {"id": "macd", "average": 0.0, "count": 0, "comments": []}

    # registry cache 各种非法形态
    Path(mk._cache_path()).parent.mkdir(parents=True, exist_ok=True)
    for content in ("[]", json.dumps({"strategies": "bad"}), json.dumps({"strategies": [{"id": "BAD ID"}]})):
        Path(mk._cache_path()).write_text(content, encoding="utf-8")
        assert mk.cached_remote() == []


def test_marketplace_refresh_scalar_payload_and_cached_invalid(monkeypatch):
    seen = []

    def fake_urlopen(req, timeout=10):
        seen.append(req.full_url)
        return FakeResp("12345")

    monkeypatch.setattr(mk.urllib.request, "urlopen", fake_urlopen)
    out = mk.refresh_registry("https://example.test/scalar.json")
    assert out == [] and seen == ["https://example.test/scalar.json"]
    assert mk.cached_remote() == []
    # 刷新失败不影响已有缓存读取
    assert mk.search("", source="remote") == []


def test_trading_paths_and_helpers(monkeypatch, tmp_path):
    p = tmp_path / "custom_trade.db"
    monkeypatch.setenv("ALPHALITH_TRADE_DB_PATH", str(p))
    assert tr._db_path() == p
    tr.create_account("envacc", 1000)
    assert p.exists()
    monkeypatch.delenv("ALPHALITH_TRADE_DB_PATH")
    assert tr._db_path().name == "trading.db"

    with pytest.raises(ValueError):
        tr.set_config(lot_size_a="abc")
    with pytest.raises(ValueError):
        tr._check_lot("buy", True, "us_stock", tr.get_config())
    assert tr._market_key("不存在股票") == "us_stock"

    # quote_price 成功 / 异常
    from alphalith import data

    class Q:
        price = 123.4

    monkeypatch.setattr(data, "_fetch_quote", lambda s, m: Q())
    assert tr.quote_price("600519") == 123.4
    assert tr._resolve_price("600519", "not-a-number") == 123.4
    tmp_resp = tr._resolve_price("600519", None)
    assert tmp_resp == 123.4
    monkeypatch.setattr(data, "_fetch_quote", lambda s, m: Q())
    monkeypatch.setattr(data, "_fetch_quote", lambda s, m: (_ for _ in ()).throw(RuntimeError("down")))
    assert tr.quote_price("600519") is None
    # 行情失败且无显式价格 → ValueError
    with pytest.raises(ValueError):
        tr._resolve_price("600519", None)


def test_trading_execute_signal_zero_budget_and_internal_error(monkeypatch):
    tr.set_config(trade_size_pct=0.0, enforce_t1=False)
    tr.create_account("b0", 1000)
    r = tr.execute_signal("b0", "NVDA", "buy", price=10.0)
    assert r["executed"] is False and "预算" in r["reason"]

    orig = tr.get_config
    monkeypatch.setattr(tr, "get_config", lambda: (_ for _ in ()).throw(RuntimeError("cfg boom")))
    r2 = tr.execute_signal("b0", "NVDA", "buy", price=10.0)
    assert r2["executed"] is False and "RuntimeError: cfg boom" in r2["reason"]
    monkeypatch.setattr(tr, "get_config", orig)


def test_trading_run_signals_price_fn_failure_and_base_broker(monkeypatch):
    tr.set_config(trade_size_pct=0.1, max_position_pct=0.5, enforce_t1=False,
                  commission_rate=0.0, min_commission=0.0, transfer_fee_rate=0.0,
                  stamp_duty_rate=0.0, slippage_bps=0.0)
    tr.create_account("rpf", 100000)
    monkeypatch.setattr(tr, "decide_for_symbol", lambda *a, **k: {
        "action": "buy", "confidence": 0.5, "reason": "sig"})
    monkeypatch.setattr(tr, "_resolve_price", lambda symbol, price: 10.0)

    def bad_price_fn(symbol):
        raise RuntimeError("quote down")

    res = tr.run_signals("rpf", ["NVDA"], strategy="unit", price_fn=bad_price_fn)
    assert res[0]["executed"] is True and res[0]["order"]["filled_price"] == pytest.approx(10.0)

    b = tr.Broker()
    with pytest.raises(NotImplementedError):
        b.submit_order("NVDA", "buy", 1)
    with pytest.raises(NotImplementedError):
        b.cancel_order(1)


def test_docs_site_unclosed_code_and_missing_content(monkeypatch, tmp_path):
    html = ds.md_to_html("```python\nprint(1)\n")
    assert html.startswith('<pre><code class="language-python">') and "print(1)" in html

    monkeypatch.setattr(ds, "CONTENT_DIR", tmp_path / "nothing")
    assert ds.available_langs() == []
    assert ds.available_pages("zh") == []
    with pytest.raises(FileNotFoundError):
        ds.build_site(tmp_path / "out")


def test_v1_path_overrides_and_home_fallback(monkeypatch, tmp_path):
    custom = tmp_path / "mkt"
    monkeypatch.setenv("ALPHALITH_MARKET_DIR", str(custom))
    assert mk._market_dir() == custom

    monkeypatch.delenv("ALPHALITH_MARKET_DIR")
    monkeypatch.delenv("ALPHALITH_DB_PATH", raising=False)
    monkeypatch.delenv("ALPHALITH_TRADE_DB_PATH", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    assert mk._market_dir() == tmp_path / "home" / ".alphalith" / "marketplace"
    assert tr._db_path() == tmp_path / "home" / ".alphalith" / "trading.db"


def test_v1_residual_branches(monkeypatch):
    bars = [_bar(c=1.0), _bar(c=2.0), _bar(c=3.0)]
    # 未识别的参数类型 → 默认值
    assert mk._resolve_num(["x"], {}, 3) == 3
    # 指标 spec 直接用参数字符串（缓存键走参数解析分支）
    ctx = mk._EvalCtx(bars, {"fast": 1})
    assert ctx.value({"indicator": "sma", "period": "fast"}, 2) == pytest.approx(3.0)
    assert ctx.value({"indicator": "sma", "period": "fast"}, 2) == pytest.approx(3.0)
    assert mk._eval_cond({"left": 1, "op": ">", "right": 0}, ctx, -1) is False
    # 私有序列函数的 period<=0 保护
    assert mk._boll_series([1.0], 0) == ([None], [None], [None])
    assert mk._vol_ratio_series([1.0], 0) == [None]
    assert mk._pct_change_series([1.0], 0) == [None]
    assert mk._rolling_extreme([1.0], 0, max) == [None]
    assert mk._zscore_series([1.0], 0) == [None]

    # check_exits 跳过均价或现价非正的脏持仓
    trash = [
        {"symbol": "NVDA", "avg_cost": 0.0, "price": 10.0, "quantity": 10, "available_qty": 10, "last_price": 10.0},
        {"symbol": "AAPL", "avg_cost": 10.0, "price": 0.0, "quantity": 10, "available_qty": 10, "last_price": 0.0},
    ]
    monkeypatch.setattr(tr, "get_positions", lambda account="default", price_fn=None: trash)
    assert tr.check_exits("sl_edge") == []

    # 非 T+1 场景下可用数量为 0 → 无可用持仓可卖
    monkeypatch.setattr(tr, "get_positions", lambda account="default", price_fn=None: [
        {"symbol": "NASDAQ:NVDA", "avg_cost": 10.0, "price": 10.0, "quantity": 10, "available_qty": 0, "last_price": 10.0},
    ])
    tr.set_config(enforce_t1=False)
    tr.create_account("sel0", 100000)
    r = tr.execute_signal("sel0", "NVDA", "sell", price=10.0)
    assert r["executed"] is False and r["reason"] == "无可用持仓可卖"


def test_v1_cli_residual_branches(monkeypatch, capsys):
    from alphalith import cli

    def run(*argv):
        capsys.readouterr()
        rc = cli.main(list(argv))
        return rc, capsys.readouterr().out

    # strategy info 打印插件代码 / rate 缺 target
    plugin = mk.StrategyManifest.from_dict({
        "id": "edgeplug", "name": "Edge Plugin", "kind": "plugin",
        "code": "def decide(bars):\n    return ('hold', 0.4, '')\n",
    })
    mk.install_strategy(plugin)
    rc, out = run("strategy", "info", "edgeplug")
    assert rc == 0 and "插件代码:" in out
    rc, out = run("strategy", "rate")
    assert rc == 1 and "请提供策略 ID" in out

    # trade summary 带持仓的文本输出
    monkeypatch.setattr(tr, "quote_price", lambda symbol: 10.0)
    tr.set_config(commission_rate=0.0, min_commission=0.0, transfer_fee_rate=0.0,
                  stamp_duty_rate=0.0, slippage_bps=0.0, enforce_t1=False)
    tr.create_account("edgecli", 100000)
    order = tr.place_order("edgecli", "600519", "buy", 100, price=10.0)
    assert order["status"] == "filled"
    rc, out = run("trade", "summary", "--account", "edgecli")
    assert rc == 0 and "600519.SS" in out and "浮盈" in out

    # trade run 未成交时输出 reason
    monkeypatch.setattr(tr, "decide_for_symbol", lambda *a, **k: {
        "action": "hold", "confidence": 0.2, "reason": "观望"})
    rc, out = run("trade", "run", "600519", "--account", "edgecli")
    assert rc == 0 and "hold" in out and "信号为 hold，不交易" in out

    # trade exits 触发后的文本输出
    monkeypatch.setattr(tr, "quote_price", lambda symbol: 13.0)
    rc, out = run("trade", "exits", "--account", "edgecli")
    assert rc == 0 and "take_profit" in out and "✅" in out and "盈亏" in out
