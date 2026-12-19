"""alerts.py 条件预警测试（CRUD + 四种条件触发 + 禁用/无行情跳过）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from alphalith import alerts


def _fake_quotes(mapping):
    """mapping: symbol -> (price, change_pct, name) 或 Exception 实例"""
    def fake(sym):
        v = mapping.get(sym)
        if v is None:
            raise RuntimeError("no quote")
        if isinstance(v, Exception):
            raise v
        price, chg, name = v
        return SimpleNamespace(quote=SimpleNamespace(
            price=price, change_pct=chg, name=name,
        ))
    return fake


def test_create_alert_validation():
    with pytest.raises(ValueError) as ei:
        alerts.create_alert("600519", "bad_type", 100)
    assert "无效条件类型" in str(ei.value)
    assert set(alerts.CONDITION_TYPES) == {
        "price_above", "price_below", "change_above", "change_below",
    }


def test_create_list_toggle_delete():
    r = alerts.create_alert("600519", "price_above", 1500, name="茅台")
    assert r["symbol"] == "600519"
    assert r["condition_type"] == "price_above"
    assert r["threshold"] == 1500
    assert isinstance(r["id"], int)

    rows = alerts.list_alerts()
    assert len(rows) == 1
    a = rows[0]
    assert a["symbol"] == "600519"
    assert a["name"] == "茅台"
    assert a["enabled"] is True
    assert a["last_triggered"] == 0  # 未触发过

    # 按 symbol 过滤（大小写不敏感）
    assert len(alerts.list_alerts(symbol="600519")) == 1
    assert alerts.list_alerts(symbol="000001") == []

    # toggle 不传 enabled → 翻转 True → False
    assert alerts.toggle_alert(r["id"]) is True
    assert alerts.list_alerts()[0]["enabled"] is False
    # 再翻回 True
    alerts.toggle_alert(r["id"])
    assert alerts.list_alerts()[0]["enabled"] is True
    # 显式设置
    assert alerts.toggle_alert(r["id"], False) is True
    assert alerts.list_alerts()[0]["enabled"] is False
    assert alerts.toggle_alert(r["id"], True) is True
    assert alerts.list_alerts()[0]["enabled"] is True
    # 不存在的 id
    assert alerts.toggle_alert(99999) is False
    assert alerts.toggle_alert(99999, True) is False

    assert alerts.delete_alert(r["id"]) is True
    assert alerts.delete_alert(r["id"]) is False
    assert alerts.list_alerts() == []


def test_check_alerts_empty():
    assert alerts.check_alerts() == []


def test_check_alerts_all_condition_types(monkeypatch):
    # AAA: 现价 120, 涨跌 +3.0
    alerts.create_alert("AAA", "price_above", 100)   # 触发
    alerts.create_alert("AAA", "price_below", 100)   # 不触发
    alerts.create_alert("AAA", "change_above", 2.0)  # 触发
    alerts.create_alert("AAA", "change_below", -2.0) # 不触发
    # BBB: 现价 80, 涨跌 -3.0
    alerts.create_alert("BBB", "price_below", 100)   # 触发
    alerts.create_alert("BBB", "change_below", -2.0) # 触发
    alerts.create_alert("BBB", "price_above", 100)   # 不触发

    monkeypatch.setattr("alphalith.data.load_market_data", _fake_quotes({
        "AAA": (120.0, 3.0, "AAA公司"),
        "BBB": (80.0, -3.0, "BBB公司"),
    }))
    triggered = alerts.check_alerts()
    got = {(t["symbol"], t["condition_type"]) for t in triggered}
    assert got == {
        ("AAA", "price_above"), ("AAA", "change_above"),
        ("BBB", "price_below"), ("BBB", "change_below"),
    }
    a = next(t for t in triggered if t["symbol"] == "AAA" and t["condition_type"] == "price_above")
    assert a["current_price"] == 120.0
    assert a["current_change_pct"] == 3.0
    assert a["name"] == "AAA公司"

    # 触发后 last_triggered 已写回数据库
    rows = {a["id"]: a for a in alerts.list_alerts()}
    for t in triggered:
        assert rows[t["id"]]["last_triggered"] > 0


def test_check_alerts_boundary_is_strict(monkeypatch):
    alerts.create_alert("AAA", "price_above", 120)  # 等于阈值不触发
    alerts.create_alert("AAA", "price_below", 120)  # 等于阈值不触发
    alerts.create_alert("AAA", "change_above", 0)
    alerts.create_alert("AAA", "change_below", 0)
    monkeypatch.setattr("alphalith.data.load_market_data",
                        _fake_quotes({"AAA": (120.0, 0.0, "AAA")}))
    assert alerts.check_alerts() == []


def test_check_alerts_skips_disabled_and_missing_quotes(monkeypatch):
    a = alerts.create_alert("AAA", "price_above", 10)
    alerts.toggle_alert(a["id"], False)  # 禁用
    alerts.create_alert("MISSING", "price_above", 10)  # 无行情
    alerts.create_alert("ERR", "price_above", 10)      # 抓取异常
    monkeypatch.setattr("alphalith.data.load_market_data", _fake_quotes({
        "AAA": (999.0, 1.0, "AAA"),
        "MISSING": None,
        "ERR": RuntimeError("boom"),
    }))
    assert alerts.check_alerts() == []
    # 禁用预警的 last_triggered 仍为 0
    rows = {r["symbol"]: r for r in alerts.list_alerts()}
    assert rows["AAA"]["last_triggered"] == 0
    assert rows["MISSING"]["last_triggered"] == 0
    assert rows["ERR"]["last_triggered"] == 0
