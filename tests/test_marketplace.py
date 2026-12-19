"""策略市场（v0.8）离线测试：DSL / 指标 / manifest / 安装导出 / 远程索引 / 评分 / CLI。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from alphalith import cli
from alphalith import marketplace as mk
from alphalith.data import Bar


# ────────────────────────────────────────────────────────────
# 夹具
# ────────────────────────────────────────────────────────────
def _bars(closes, volumes=None, highs=None, lows=None, opens=None):
    n = len(closes)
    volumes = volumes or [1000.0] * n
    highs = highs or [c + 0.5 for c in closes]
    lows = lows or [c - 0.5 for c in closes]
    opens = opens or [c for c in closes]
    return [
        Bar(f"2026-01-{i + 1:02d}", opens[i], highs[i], lows[i], closes[i], volumes[i])
        for i in range(n)
    ]


class FakeResp:
    def __init__(self, payload, status=200):
        self._body = payload if isinstance(payload, (str, bytes)) else json.dumps(payload).encode("utf-8")
        self.status = status

    def read(self):
        return self._body if isinstance(self._body, bytes) else self._body.encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _rule_manifest(**over):
    data = {
        "id": "test_rule",
        "name": "测试规则",
        "kind": "rule",
        "confidence": 0.7,
        "params": {"entry": 10.0},
        "rules": {
            "buy": {"left": {"price": "close"}, "op": ">", "right": {"param": "entry"}},
            "sell": {"left": {"price": "close"}, "op": "<", "right": {"param": "entry"}},
        },
    }
    data.update(over)
    return mk.StrategyManifest.from_dict(data, source="installed")


# ────────────────────────────────────────────────────────────
# 指标
# ────────────────────────────────────────────────────────────
def test_indicator_sma_ema():
    bars = _bars([1, 2, 3, 4, 5])
    sma = mk.indicator_series(bars, "sma", period=3)
    assert sma[:2] == [None, None]
    assert sma[2] == pytest.approx(2.0)
    assert sma[4] == pytest.approx(4.0)
    ema = mk.indicator_series(bars, "ema", period=3)
    assert ema[1] is None
    assert ema[2] == pytest.approx(2.0)  # 前 3 日均值作种子
    assert ema[3] == pytest.approx(3.0)  # k=0.5 → 4*0.5 + 2*0.5
    assert ema[4] == pytest.approx(4.0)
    assert mk.indicator_series(bars, "sma", period=10) == [None] * 5
    assert mk.indicator_series(bars, "sma", period=0) == [None] * 5


def test_indicator_rsi_up_down_and_range():
    up = _bars([float(i) for i in range(1, 20)])
    rsi_up = mk.indicator_series(up, "rsi", period=14)
    assert rsi_up[13] is None and rsi_up[14] == pytest.approx(100.0)
    down = _bars([float(20 - i) for i in range(1, 20)])
    rsi_down = mk.indicator_series(down, "rsi", period=14)
    assert rsi_down[14] == pytest.approx(0.0)
    mixed = _bars([10, 11, 10, 11, 10, 11, 10, 11, 10, 11, 10, 11, 10, 11, 10, 11])
    rsi_mixed = mk.indicator_series(mixed, "rsi", period=14)
    assert rsi_mixed[13] is None and rsi_mixed[14] is not None and 0 < rsi_mixed[14] < 100
    assert mk.indicator_series(_bars([1.0]), "rsi", period=14) == [None]


def test_indicator_macd_and_bollinger():
    bars = _bars([float(10 + i * 0.5) for i in range(60)])
    dif = mk.indicator_series(bars, "macd", fast=12, slow=26, signal=9)
    dea = mk.indicator_series(bars, "macd_signal", fast=12, slow=26, signal=9)
    hist = mk.indicator_series(bars, "macd_hist", fast=12, slow=26, signal=9)
    assert len(dif) == len(dea) == len(hist) == 60
    assert dif[24] is None and dif[25] is not None  # slow-1 预热
    assert dea[32] is None and dea[33] is not None  # slow-1 + signal-1
    assert hist[40] == pytest.approx(dif[40] - dea[40])
    assert dif[-1] > 0  # 持续上涨 DIF 为正

    upper = mk.indicator_series(bars, "boll_upper", period=20, std=2.0)
    mid = mk.indicator_series(bars, "boll_mid", period=20)
    lower = mk.indicator_series(bars, "boll_lower", period=20, std=2.0)
    assert upper[18] is None and mid[19] is not None
    assert upper[-1] > mid[-1] > lower[-1]
    # 常数序列：上下轨等于中轨
    flat = _bars([5.0] * 30)
    assert mk.indicator_series(flat, "boll_upper", period=20)[-1] == pytest.approx(5.0)


def test_indicator_volume_momentum_extremes_zscore():
    bars = _bars(
        [10.0] * 20 + [12.0],
        volumes=[100.0] * 20 + [250.0],
        highs=[10.5] * 20 + [13.0],
        lows=[9.5] * 20 + [9.0],
    )
    vr = mk.indicator_series(bars, "vol_ratio", period=20)
    assert vr[19] is None
    assert vr[20] == pytest.approx(2.5)
    pct = mk.indicator_series(bars, "pct_change", period=5)
    assert pct[20] == pytest.approx(0.2)
    assert pct[19] == pytest.approx(0.0)
    assert mk.indicator_series(bars, "momentum", period=5)[20] == pytest.approx(0.2)
    assert mk.indicator_series(bars, "high_n", period=20)[-1] == pytest.approx(13.0)
    assert mk.indicator_series(bars, "low_n", period=20)[-1] == pytest.approx(9.0)
    assert mk.indicator_series(bars, "low_n", period=20)[19] == pytest.approx(9.5)

    z = mk.indicator_series(_bars([1.0] * 12), "zscore", period=10)
    assert z[-1] == pytest.approx(0.0)  # 方差为 0
    z2 = mk.indicator_series(_bars([float(i) for i in range(1, 13)]), "zscore", period=10)
    assert z2[-1] is not None and z2[-1] > 1.0  # 末端显著高于均值
    assert mk.indicator_series(bars, "no_such", period=5) == [None] * len(bars)


# ────────────────────────────────────────────────────────────
# DSL 求值
# ────────────────────────────────────────────────────────────
def test_eval_condition_comparisons_and_combinators():
    bars = _bars([10.0, 12.0])
    p = {"x": 11.0}
    assert mk.eval_condition({"left": {"price": "close"}, "op": ">", "right": 11}, bars)
    assert mk.eval_condition({"left": {"price": "close"}, "op": ">=", "right": {"param": "x"}}, bars, p)
    assert not mk.eval_condition({"left": {"price": "close"}, "op": "<", "right": 11}, bars)
    assert mk.eval_condition({"left": {"price": "low"}, "op": "<=", "right": {"price": "open"}}, bars)
    assert mk.eval_condition({"left": {"const": 2}, "op": "==", "right": 2}, bars)
    assert mk.eval_condition({"left": {"const": 2}, "op": "!=", "right": 3}, bars)
    assert mk.eval_condition({"left": {"price": "close"}, "op": "between", "low": 11, "high": 13}, bars)
    assert mk.eval_condition({"left": {"price": "close"}, "op": "between", "right": [11, 13]}, bars)
    assert not mk.eval_condition({"left": {"price": "close"}, "op": "between", "low": 20, "high": 30}, bars)
    assert not mk.eval_condition({"left": {"price": "close"}, "op": "between"}, bars)
    # 组合子
    cond = {"all": [
        {"left": {"price": "close"}, "op": ">", "right": 10},
        {"any": [
            {"left": {"price": "close"}, "op": "<", "right": 5},
            {"not": {"left": {"price": "close"}, "op": "<", "right": 11}},
        ]},
    ]}
    assert mk.eval_condition(cond, bars)
    assert not mk.eval_condition({"all": []}, bars)
    assert not mk.eval_condition({"any": []}, bars)
    assert not mk.eval_condition({"left": 1, "op": "??", "right": 1}, bars)
    assert not mk.eval_condition("bad", bars)
    assert not mk.eval_condition({"left": {"price": "close"}, "op": ">", "right": 1}, [])
    assert not mk.eval_condition({"left": {"price": "bogus"}, "op": ">", "right": 1}, bars)
    assert not mk.eval_condition({"left": {"indicator": "sma", "period": 5}, "op": ">", "right": 1}, bars)
    assert not mk.eval_condition({"left": {"const": True}, "op": ">", "right": 0}, bars)


def test_eval_cross_above_and_below():
    up = _bars([9.0, 11.0])
    down = _bars([11.0, 9.0])
    flat = _bars([10.5, 11.0])
    cross_up = {"left": {"price": "close"}, "op": "cross_above", "right": 10.0}
    cross_down = {"left": {"price": "close"}, "op": "cross_below", "right": 10.0}
    assert mk.eval_condition(cross_up, up)
    assert not mk.eval_condition(cross_up, _bars([11.0]))
    assert not mk.eval_condition(cross_up, _bars([9.0]))
    assert not mk.eval_condition(cross_up, flat)  # 前值已在上方，不算上穿
    assert mk.eval_condition(cross_down, down)
    assert not mk.eval_condition(cross_down, up)


def test_manifest_validation_errors():
    base = {"id": "ok_id", "name": "ok", "kind": "rule", "rules": {"buy": True}}
    mk.StrategyManifest.from_dict(base)  # 合法
    for over, msg in [
        ({"id": "Bad ID"}, "非法策略 ID"),
        ({"id": "x"}, "非法策略 ID"),
        ({"kind": "weird"}, "未知策略类型"),
        ({"kind": "builtin", "builtin": "nope"}, "内置策略不存在"),
        ({"rules": {}}, "至少需要"),
        ({"rules": {"buy": "nope"}}, "必须是条件对象"),
        ({"kind": "plugin", "code": "x = 1"}, "decide(bars)"),
        ({"params": []}, "params 必须是对象"),
        ({"rules": []}, "rules 必须是对象"),
    ]:
        data = {**base, **over}
        with pytest.raises(mk.MarketplaceError) as ei:
            mk.StrategyManifest.from_dict(data)
        assert msg in str(ei.value)
    with pytest.raises(mk.MarketplaceError):
        mk.StrategyManifest.from_dict("not a dict")  # type: ignore[arg-type]


def test_manifest_normalization_roundtrip():
    m = mk.StrategyManifest.from_dict({
        "id": "  My_Rule ", "name": "x", "kind": "RULE",
        "tags": "trend", "market": "a_stock", "confidence": 3, "min_bars": -5,
        "rules": {"buy": True}, "extra_ignored": 1,
    })
    assert m.id == "my_rule" and m.kind == "rule"
    assert m.tags == ["trend"] and m.market == ["a_stock"]
    assert m.confidence == 1.0 and m.min_bars == 0
    d = m.to_dict()
    assert "source" not in d and "code" not in d and "builtin" not in d
    assert "extra_ignored" not in d
    m2 = mk.StrategyManifest.from_dict(d)
    assert m2.to_dict() == d
    bad_conf = mk.StrategyManifest.from_dict({"id": "aa", "name": "n", "rules": {"buy": True}, "confidence": "x", "min_bars": "y"})
    assert bad_conf.confidence == 0.6 and bad_conf.min_bars == 0
    # 显式 name 为空时回退到 id
    m3 = mk.StrategyManifest.from_dict({"id": "aa", "name": "  ", "rules": {"buy": True}})
    assert m3.name == "aa"


def test_catalog_builtin_and_community():
    cats = mk.catalog()
    builtins = [m for m in cats if m.kind == "builtin"]
    rules = [m for m in cats if m.kind == "rule"]
    assert len(builtins) == 6
    assert {b.builtin for b in builtins} == {"ma_cross", "macd", "rsi", "bollinger", "momentum", "reversal"}
    assert all("builtin" in b.tags and b.source == "builtin" for b in builtins)
    assert len(rules) == 6
    assert {r.id for r in rules} == {
        "golden_cross_volume", "rsi_reversal", "boll_breakout",
        "macd_cross", "momentum_breakout", "mean_reversion_z",
    }
    assert len({m.id for m in cats}) == len(cats)
    assert all(m.author == "alphalith-community" for m in rules)


def test_rule_strategy_buy_sell_hold_conflict_and_min_bars():
    m = _rule_manifest()
    assert mk.evaluate_rule_strategy(m, _bars([11.0]))[0] == "buy"
    act, conf, reason = mk.evaluate_rule_strategy(m, _bars([9.0]))
    assert act == "sell" and conf == pytest.approx(0.7)
    assert "测试规则" in reason
    assert mk.evaluate_rule_strategy(m, _bars([10.0]))[0] == "hold"
    assert mk.evaluate_rule_strategy(m, [])[0] == "hold"

    # 多空条件同时成立 → hold
    both = _rule_manifest(rules={"buy": True, "sell": True})
    act, _, reason = mk.evaluate_rule_strategy(both, _bars([11.0]))
    assert act == "hold" and "冲突" in reason or "同时" in reason
    # min_bars 不足
    mb = _rule_manifest(min_bars=5)
    act, _, reason = mk.evaluate_rule_strategy(mb, _bars([11.0]))
    assert act == "hold" and "数据不足" in reason
    # 只有 sell 规则
    only_sell = _rule_manifest(rules={"sell": True})
    assert mk.evaluate_rule_strategy(only_sell, _bars([11.0]))[0] == "sell"


def test_community_rules_evaluate_on_real_shapes():
    up = _bars([float(10 + i * 0.3) for i in range(60)], volumes=[1000.0] * 50 + [5000.0] * 10)
    down = _bars([float(40 - i * 0.3) for i in range(60)])
    flat = _bars([10.0] * 60)
    for m in [x for x in mk.catalog() if x.source == "community"]:
        for bars in (up, down, flat):
            action, conf, reason = mk.evaluate_rule_strategy(m, bars)
            assert action in ("buy", "sell", "hold")
            assert 0.0 <= conf <= 1.0
            assert m.name in reason
        # 数据不足时全部 hold
        assert mk.evaluate_rule_strategy(m, _bars([10.0, 10.1]))[0] == "hold"
    # RSI 超卖反弹：持续下跌 RSI→0 → buy
    rsi_m = next(x for x in mk.catalog() if x.id == "rsi_reversal")
    assert mk.evaluate_rule_strategy(rsi_m, down)[0] == "buy"
    assert mk.evaluate_rule_strategy(rsi_m, up)[0] == "sell"
    # 金叉放量：上涨 + 末端放量 → buy
    gcv = next(x for x in mk.catalog() if x.id == "golden_cross_volume")
    assert mk.evaluate_rule_strategy(gcv, up)[0] == "buy"


def test_plugin_strategy_behaviour():
    code = 'def decide(bars):\n    return ("buy", 0.9, "always")\n'
    m = mk.StrategyManifest.from_dict({"id": "plug", "name": "插件", "kind": "plugin", "code": code})
    fn = mk.build_decide_fn(m)
    assert fn(_bars([10.0])) == ("buy", 0.9, "always")

    dict_code = 'def decide(bars):\n    return {"action": "SELL", "confidence": 2, "reason": "r"}\n'
    m2 = mk.StrategyManifest.from_dict({"id": "plug2", "name": "p", "kind": "plugin", "code": dict_code})
    assert mk.build_decide_fn(m2)([]) == ("sell", 1.0, "r")

    bad_code = 'def decide(bars):\n    return ("short", "x")\n'
    m3 = mk.StrategyManifest.from_dict({"id": "plug3", "name": "p", "kind": "plugin", "code": bad_code})
    act, conf, reason = mk.build_decide_fn(m3)([])
    assert act == "hold" and conf == 0.5

    boom = 'def decide(bars):\n    raise RuntimeError("boom")\n'
    m4 = mk.StrategyManifest.from_dict({"id": "plug4", "name": "p", "kind": "plugin", "code": boom})
    act, conf, reason = mk.build_decide_fn(m4)([])
    assert act == "hold" and "插件异常" in reason

    badret = 'def decide(bars):\n    return 123\n'
    m5 = mk.StrategyManifest.from_dict({"id": "plug5", "name": "p", "kind": "plugin", "code": badret})
    act, _, reason = mk.build_decide_fn(m5)([])
    assert act == "hold" and "格式错误" in reason

    syntax = 'def decide(bars):\n    return (\n'
    m6 = mk.StrategyManifest.from_dict({"id": "plug6", "name": "p", "kind": "plugin", "code": syntax})
    act, _, reason = mk.build_decide_fn(m6)([])
    assert act == "hold" and "插件加载失败" in reason

    nodes = 'def decide(bars):\n    return ("hold", 0.5, "noop")\n'
    m7 = mk.StrategyManifest.from_dict({"id": "plug7", "name": "p", "kind": "plugin", "code": nodes})
    assert mk.build_decide_fn(m7)([]) == ("hold", 0.5, "noop")


# ────────────────────────────────────────────────────────────
# 安装 / 导出 / 导入 / 校验和
# ────────────────────────────────────────────────────────────
def test_install_uninstall_and_force():
    assert mk.list_installed() == []
    m = mk.install("golden_cross_volume")
    assert m.source == "installed"
    assert [x.id for x in mk.list_installed()] == ["golden_cross_volume"]
    assert (Path(mk._installed_dir()) / "golden_cross_volume.json").exists()
    with pytest.raises(mk.MarketplaceError) as ei:
        mk.install("golden_cross_volume")
    assert "已安装" in str(ei.value)
    m2 = mk.install("golden_cross_volume", force=True)
    assert m2.id == "golden_cross_volume"
    with pytest.raises(mk.MarketplaceError) as ei:
        mk.install("ma_cross")
    assert "内置策略" in str(ei.value)
    with pytest.raises(mk.MarketplaceError) as ei:
        mk.install("does_not_exist")
    assert "找不到" in str(ei.value)
    assert mk.uninstall("golden_cross_volume") is True
    assert mk.uninstall("golden_cross_volume") is False
    assert mk.list_installed() == []


def test_install_corrupt_installed_file_is_skipped():
    d = mk._installed_dir()
    (d / "broken.json").write_text("{bad json", encoding="utf-8")
    (d / "not_manifest.json").write_text(json.dumps({"id": "BAD ID", "name": "x"}), encoding="utf-8")
    assert mk.list_installed() == []


def test_export_install_file_roundtrip_and_checksum(tmp_path):
    mk.install("rsi_reversal")
    out = mk.export_strategy("rsi_reversal", tmp_path / "packs" / "rsi.json")
    bundle = json.loads(out.read_text(encoding="utf-8"))
    assert bundle["format"] == mk.BUNDLE_FORMAT
    assert bundle["checksum"] == mk.manifest_checksum(bundle["manifest"])
    assert "exported_at" in bundle
    mk.uninstall("rsi_reversal")
    m = mk.install_file(out)
    assert m.id == "rsi_reversal" and m.source == "installed"
    assert [x.id for x in mk.list_installed()] == ["rsi_reversal"]
    # 重复安装
    with pytest.raises(mk.MarketplaceError):
        mk.install_file(out)
    assert mk.install_file(out, force=True).id == "rsi_reversal"

    # 篡改 manifest → 校验和不匹配
    tampered = json.loads(out.read_text(encoding="utf-8"))
    tampered["manifest"]["name"] = "被篡改"
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(tampered, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(mk.MarketplaceError) as ei:
        mk.install_file(bad, force=True)
    assert "校验和" in str(ei.value)

    # 裸 manifest（无 bundle 包装）
    mk.uninstall("rsi_reversal")
    bare = tmp_path / "bare.json"
    raw = dict(bundle["manifest"])
    bare.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    assert mk.install_file(bare).id == "rsi_reversal"

    # 错误输入
    with pytest.raises(mk.MarketplaceError) as ei:
        mk.install_file(tmp_path / "missing.json")
    assert "不存在" in str(ei.value)
    (tmp_path / "notjson.json").write_text("{oops", encoding="utf-8")
    with pytest.raises(mk.MarketplaceError):
        mk.install_file(tmp_path / "notjson.json")
    (tmp_path / "list.json").write_text("[1,2]", encoding="utf-8")
    with pytest.raises(mk.MarketplaceError) as ei:
        mk.install_file(tmp_path / "list.json")
    assert "根节点" in str(ei.value)
    (tmp_path / "badmanifest.json").write_text(json.dumps({"manifest": "x"}), encoding="utf-8")
    with pytest.raises(mk.MarketplaceError):
        mk.install_file(tmp_path / "badmanifest.json")
    with pytest.raises(mk.MarketplaceError):
        mk.export_strategy("nope", tmp_path / "x.json")
    with pytest.raises(mk.MarketplaceError):
        mk.export_strategy("ma_cross", tmp_path / "x.json")


# ────────────────────────────────────────────────────────────
# 搜索 / 评分 / 远程索引
# ────────────────────────────────────────────────────────────
def test_search_filters():
    assert any(m.id == "golden_cross_volume" for m in mk.search("放量"))
    assert any(m.id == "golden_cross_volume" for m in mk.search("GOLDEN"))
    assert any(m.id == "rsi_reversal" for m in mk.search("", tag="rsi"))
    community = mk.search("", source="community")
    assert len(community) == 6 and all(m.source == "community" for m in community)
    builtin = mk.search("", source="builtin")
    assert len(builtin) == 6
    assert mk.search("zzz-not-found") == []

    mk.install("golden_cross_volume")
    inst = mk.search("", source="installed")
    assert [m.id for m in inst] == ["golden_cross_volume"]
    # 已安装优先排在前面且不重复
    res = mk.search("golden")
    assert [m.id for m in res] == ["golden_cross_volume"]
    assert res[0].source == "installed"
    assert mk.search("golden", include_installed=False)[0].source == "community"


def test_rate_and_rating_summary():
    with pytest.raises(mk.MarketplaceError) as ei:
        mk.rate("golden_cross_volume", 0)
    assert "1-5" in str(ei.value)
    with pytest.raises(mk.MarketplaceError):
        mk.rate("golden_cross_volume", 6)
    with pytest.raises(mk.MarketplaceError):
        mk.rate("golden_cross_volume", "abc")  # type: ignore[arg-type]
    with pytest.raises(mk.MarketplaceError) as ei:
        mk.rate("unknown_strategy", 5)
    assert "未知策略" in str(ei.value)

    empty = mk.rating_summary("golden_cross_volume")
    assert empty == {"id": "golden_cross_volume", "average": 0.0, "count": 0, "comments": []}
    mk.rate("golden_cross_volume", 5, "很棒")
    s = mk.rate("golden_cross_volume", 3, "一般")
    assert s["count"] == 2 and s["average"] == 4.0
    assert s["comments"][-1] == {"stars": 3, "comment": "一般"}
    assert mk.rating_summary("golden_cross_volume")["average"] == 4.0
    # 损坏的 ratings.json 容错
    Path(mk._ratings_path()).write_text("{oops", encoding="utf-8")
    assert mk.rating_summary("golden_cross_volume")["count"] == 0


def test_remote_registry_refresh_with_cache(monkeypatch):
    monkeypatch.delenv("ALPHALITH_MARKETPLACE_URL", raising=False)
    with pytest.raises(mk.MarketplaceError) as ei:
        mk.refresh_registry()
    assert "未配置" in str(ei.value)

    remote_manifest = {
        "id": "remote_alpha",
        "name": "远程策略",
        "kind": "rule",
        "description": "from remote",
        "rules": {"buy": {"left": {"price": "close"}, "op": ">", "right": 10}},
    }
    captured = {}

    def fake_urlopen(req, timeout=10):
        captured["url"] = req.full_url if hasattr(req, "full_url") else str(req)
        captured["ua"] = req.get_header("User-agent")
        return FakeResp({"strategies": [remote_manifest, {"id": "BAD ID"}]})

    monkeypatch.setattr(mk.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("ALPHALITH_MARKETPLACE_URL", "https://example.test/index.json")
    assert mk.registry_url() == "https://example.test/index.json"
    items = mk.refresh_registry()
    assert [m.id for m in items] == ["remote_alpha"]
    assert items[0].source == "remote"
    assert captured["url"] == "https://example.test/index.json"
    assert "alphalith-marketplace" in captured["ua"]
    cache = json.loads(Path(mk._cache_path()).read_text(encoding="utf-8"))
    assert cache["url"] == "https://example.test/index.json" and len(cache["strategies"]) == 1

    # 缓存生效于 catalog / search / install
    assert any(m.id == "remote_alpha" for m in mk.cached_remote())
    assert any(m.id == "remote_alpha" for m in mk.search("", source="remote"))
    m = mk.install("remote_alpha")
    assert m.id == "remote_alpha"

    # list 形式返回
    monkeypatch.setattr(mk.urllib.request, "urlopen", lambda req, timeout=10: FakeResp([remote_manifest]))
    assert len(mk.refresh_registry("https://example.test/list.json")) == 1

    # 非数组 strategies → 报错
    monkeypatch.setattr(mk.urllib.request, "urlopen", lambda req, timeout=10: FakeResp({"strategies": "bad"}))
    with pytest.raises(mk.MarketplaceError) as ei:
        mk.refresh_registry("https://example.test/bad.json")
    assert "格式错误" in str(ei.value)

    # 网络异常 → MarketplaceError
    def boom(req, timeout=10):
        raise OSError("network down")

    monkeypatch.setattr(mk.urllib.request, "urlopen", boom)
    with pytest.raises(mk.MarketplaceError) as ei:
        mk.refresh_registry("https://example.test/x.json")
    assert "获取失败" in str(ei.value)

    # 缓存损坏容错
    Path(mk._cache_path()).write_text("{oops", encoding="utf-8")
    assert mk.cached_remote() == []


# ────────────────────────────────────────────────────────────
# 决策器解析 / 回测集成
# ────────────────────────────────────────────────────────────
def test_get_decide_fn_resolves_builtin_rule_plugin_and_unknown():
    from alphalith.backtest import STRATEGIES, llm_decide_factory
    assert mk.get_decide_fn("rsi") is STRATEGIES["rsi"]
    assert callable(mk.get_decide_fn("llm"))
    assert mk.get_decide_fn("golden_cross_volume")(_bars([10.0] * 30))[0] in ("buy", "sell", "hold")
    assert "rsi_reversal" in mk.available_strategy_ids()
    assert "ma_cross" in mk.available_strategy_ids()

    plugin = mk.StrategyManifest.from_dict({
        "id": "always_buy", "name": "always", "kind": "plugin",
        "code": 'def decide(bars):\n    return ("buy", 0.8, "always")\n',
    })
    mk.install_strategy(plugin)
    assert mk.get_decide_fn("always_buy")([]) == ("buy", 0.8, "always")
    assert "always_buy" in mk.available_strategy_ids()

    with pytest.raises(mk.UnknownStrategyError) as ei:
        mk.get_decide_fn("no_such_strategy")
    assert "未知策略" in str(ei.value)
    assert isinstance(ei.value, ValueError) and isinstance(ei.value, mk.MarketplaceError)
    # 空 ID 也按未知策略处理
    with pytest.raises(mk.UnknownStrategyError):
        mk.get_decide_fn("")


def test_backtest_with_marketplace_rule_and_plugin(monkeypatch):
    import alphalith.backtest as bt

    bars = _bars([10.0 + i * 0.1 for i in range(60)], volumes=[1000.0] * 60)
    monkeypatch.setattr(bt, "load_history", lambda symbol, days=90: bars)
    r = bt.run_backtest("600519", days=60, horizon=5, strategy="golden_cross_volume")
    assert r.strategy == "golden_cross_volume"
    assert r.bars == 60 and len(r.trades) == 55
    assert r.n_buy >= 0

    plugin = mk.StrategyManifest.from_dict({
        "id": "always_buy_bt", "name": "always", "kind": "plugin",
        "code": 'def decide(bars):\n    return ("buy", 0.8, "always")\n',
    })
    mk.install_strategy(plugin)
    r2 = bt.run_backtest("NVDA", days=60, horizon=5, strategy="always_buy_bt")
    assert r2.n_buy == 55 and r2.n_sell == 0

    with pytest.raises(mk.UnknownStrategyError):
        bt.run_backtest("600519", days=60, horizon=5, strategy="nope_strategy")


# ────────────────────────────────────────────────────────────
# CLI
# ────────────────────────────────────────────────────────────
def _run_cli(capsys, *argv):
    rc = cli.main(list(argv))
    out = capsys.readouterr().out
    return rc, out


def test_cli_strategy_browse_search_info(capsys):
    rc, out = _run_cli(capsys, "strategy", "list")
    assert rc == 0 and "golden_cross_volume" in out and "[community]" in out and "[builtin" in out
    rc, out = _run_cli(capsys, "strategy", "list", "--installed")
    assert rc == 0 and "（暂无策略）" in out
    rc, out = _run_cli(capsys, "strategy", "list", "--source", "community", "--json")
    data = json.loads(out)
    assert rc == 0 and len(data) == 6 and all(x["source"] == "community" for x in data)

    rc, out = _run_cli(capsys, "strategy", "search")
    assert rc == 1 and "关键词" in out
    rc, out = _run_cli(capsys, "strategy", "search", "放量")
    assert rc == 0 and "golden_cross_volume" in out
    rc, out = _run_cli(capsys, "strategy", "search", "zzzz-nothing")
    assert rc == 0 and "未找到" in out
    rc, out = _run_cli(capsys, "strategy", "search", "rsi", "--json")
    assert rc == 0 and all("rsi" in x["id"] or "rsi" in " ".join(x["tags"]) for x in json.loads(out))

    rc, out = _run_cli(capsys, "strategy", "info")
    assert rc == 1
    rc, out = _run_cli(capsys, "strategy", "info", "nope")
    assert rc == 1 and "未知策略" in out
    rc, out = _run_cli(capsys, "strategy", "info", "macd")
    assert rc == 0 and "内置实现: macd" in out and "类型: builtin" in out
    rc, out = _run_cli(capsys, "strategy", "info", "macd_cross")
    assert rc == 0 and "规则:" in out and "参数:" in out
    rc, out = _run_cli(capsys, "strategy", "info", "golden_cross_volume", "--json")
    payload = json.loads(out)
    assert rc == 0 and payload["manifest"]["id"] == "golden_cross_volume"
    assert payload["rating"]["count"] == 0


def test_cli_strategy_install_export_rate_uninstall(tmp_path, capsys):
    rc, out = _run_cli(capsys, "strategy", "install")
    assert rc == 1
    rc, out = _run_cli(capsys, "strategy", "install", "golden_cross_volume")
    assert rc == 0 and "策略已安装" in out
    rc, out = _run_cli(capsys, "strategy", "list", "--installed")
    assert rc == 0 and "golden_cross_volume" in out
    rc, out = _run_cli(capsys, "strategy", "install", "golden_cross_volume")
    assert rc == 1 and "已安装" in out
    rc, out = _run_cli(capsys, "strategy", "install", "golden_cross_volume", "--force")
    assert rc == 0

    rc, out = _run_cli(capsys, "strategy", "export", "golden_cross_volume")
    assert rc == 1
    target = str(tmp_path / "gcv.json")
    rc, out = _run_cli(capsys, "strategy", "export", "golden_cross_volume", "--output", target)
    assert rc == 0 and Path(target).exists()

    rc, out = _run_cli(capsys, "strategy", "rate", "golden_cross_volume")
    assert rc == 1 and "1-5" in out  # 缺少 --stars 先行拦截
    rc, out = _run_cli(capsys, "strategy", "rate", "golden_cross_volume", "--stars", "5", "--comment", "稳")
    assert rc == 0 and "已评分" in out and "5.00" in out
    rc, out = _run_cli(capsys, "strategy", "info", "golden_cross_volume")
    assert rc == 0 and "评分: ★5.00" in out and "稳" in out

    rc, out = _run_cli(capsys, "strategy", "uninstall")
    assert rc == 1
    rc, out = _run_cli(capsys, "strategy", "uninstall", "golden_cross_volume")
    assert rc == 0 and "已卸载" in out
    rc, out = _run_cli(capsys, "strategy", "uninstall", "golden_cross_volume")
    assert rc == 1 and "未安装" in out

    # install --file（先导出，再导入）
    rc, out = _run_cli(capsys, "strategy", "install", "--file", target)
    assert rc == 0 and "策略已安装" in out


def test_cli_strategy_refresh_and_errors(monkeypatch, capsys):
    monkeypatch.setattr(mk, "refresh_registry", lambda: [mk.get_manifest("macd")])
    rc, out = _run_cli(capsys, "strategy", "refresh")
    assert rc == 0 and "远程索引已刷新：1" in out

    def boom():
        raise mk.MarketplaceError("离线了")

    monkeypatch.setattr(mk, "refresh_registry", boom)
    rc, out = _run_cli(capsys, "strategy", "refresh")
    assert rc == 1 and "离线了" in out


def test_cli_backtest_unknown_strategy(monkeypatch, capsys):
    import alphalith.backtest as bt

    called = {"n": 0}

    def fake_history(symbol, days=90):
        called["n"] += 1
        return []

    monkeypatch.setattr(bt, "load_history", fake_history)
    rc, out = _run_cli(capsys, "backtest", "600519", "--strategy", "nope_strategy")
    assert rc == 2 and "未知策略" in out
    assert called["n"] == 0  # 策略解析失败发生在拉 K 线之前
