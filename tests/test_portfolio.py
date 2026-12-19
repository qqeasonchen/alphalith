"""portfolio.py 持仓追踪测试（加权成本、汇总盈亏、行情降级）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from alphalith import portfolio as pf


def _fake_quote(price, change_pct=0.0, name="", source="sina"):
    return SimpleNamespace(quote=SimpleNamespace(
        price=price, change_pct=change_pct, name=name, source=source,
    ))


def test_add_position_new():
    r = pf.add_position("600519", 1500.0, 100, name="贵州茅台",
                        market="a_stock", entry_date="2026-01-02", notes="底仓")
    assert r["updated"] is False
    assert r["symbol"] == "600519"
    assert isinstance(r["id"], int)
    rows = pf.list_positions()
    assert len(rows) == 1
    p = rows[0]
    assert p["symbol"] == "600519"
    assert p["entry_price"] == 1500.0
    assert p["quantity"] == 100
    assert p["name"] == "贵州茅台"
    assert p["notes"] == "底仓"
    assert p["entry_date"] == "2026-01-02"


def test_add_position_existing_uses_weighted_average():
    pf.add_position("nvda", 100.0, 10)
    r = pf.add_position("NVDA", 200.0, 30, notes="加仓")
    assert r["updated"] is True
    pos = pf.list_positions()[0]
    # (100*10 + 200*30) / 40 = 175
    assert pos["entry_price"] == pytest.approx(175.0)
    assert pos["quantity"] == pytest.approx(40)
    assert pos["notes"] == "加仓"
    assert pos["name"] == ""  # 已存在记录不覆盖名称（首次未传 name）


def test_add_position_existing_zero_total_quantity_falls_back_to_price():
    pf.add_position("X", 10.0, 5)
    r = pf.add_position("X", 20.0, -5)
    assert r["updated"] is True
    assert pf.list_positions()[0]["entry_price"] == pytest.approx(20.0)


def test_update_position_fields():
    pid = pf.add_position("600519", 100.0, 10)["id"]
    assert pf.update_position(pid, entry_price=120.0) is True
    assert pf.list_positions()[0]["entry_price"] == 120.0

    assert pf.update_position(pid, quantity=20) is True
    assert pf.list_positions()[0]["quantity"] == 20

    assert pf.update_position(pid, notes="改备注") is True
    assert pf.list_positions()[0]["notes"] == "改备注"

    # 不传任何字段 → False
    assert pf.update_position(pid) is False
    # 不存在的 id → False
    assert pf.update_position(9999, entry_price=1.0) is False


def test_remove_position():
    pid = pf.add_position("600519", 100.0, 10)["id"]
    assert pf.remove_position(pid) is True
    assert pf.remove_position(pid) is False
    assert pf.list_positions() == []


def test_get_summary_empty():
    s = pf.get_summary()
    assert s == {"positions": [], "total_cost": 0, "total_value": 0,
                "total_pnl": 0, "total_pnl_pct": 0, "count": 0}


def test_get_summary_computes_pnl_with_quotes(monkeypatch):
    pf.add_position("600519", 100.0, 10)
    pf.add_position("NVDA", 200.0, 5, name="英伟达")
    def fake_quote(sym):
        if sym == "600519":
            return _fake_quote(120.0, change_pct=2.5, name="贵州茅台")
        return _fake_quote(180.0, change_pct=2.5, name="")  # 行情无名称时保留原名称

    monkeypatch.setattr("alphalith.data.load_market_data", fake_quote)
    s = pf.get_summary()
    assert s["count"] == 2
    # 成本 100*10 + 200*5 = 2000；市值 120*10 + 180*5 = 2100
    assert s["total_cost"] == 2000.0
    assert s["total_value"] == 2100.0
    assert s["total_pnl"] == 100.0
    assert s["total_pnl_pct"] == 5.0

    by_sym = {p["symbol"]: p for p in s["positions"]}
    a = by_sym["600519"]
    assert a["current_price"] == 120.0
    assert a["market_value"] == 1200.0
    assert a["pnl"] == 200.0
    assert a["pnl_pct"] == 20.0
    assert a["name"] == "贵州茅台"
    assert a["source"] == "sina"

    b = by_sym["NVDA"]
    assert b["current_price"] == 180.0
    assert b["pnl"] == -100.0
    assert b["pnl_pct"] == -10.0
    assert b["name"] == "英伟达"  # 行情无名称时保留原名称


def test_get_summary_falls_back_to_cost_on_quote_error(monkeypatch):
    pf.add_position("600519", 100.0, 10)

    def boom(sym):
        raise RuntimeError("offline")

    monkeypatch.setattr("alphalith.data.load_market_data", boom)
    s = pf.get_summary()
    p = s["positions"][0]
    assert p["current_price"] == 100.0
    assert p["market_value"] == 1000.0
    assert p["pnl"] == 0
    assert p["source"] == "n/a"
    assert s["total_cost"] == 1000.0
    assert s["total_value"] == 1000.0
    assert s["total_pnl"] == 0
    assert s["total_pnl_pct"] == 0


def test_get_summary_zero_cost_avoids_division_by_zero(monkeypatch):
    pf.add_position("ZERO", 0.0, 10)
    monkeypatch.setattr("alphalith.data.load_market_data",
                        lambda sym: _fake_quote(5.0))
    s = pf.get_summary()
    assert s["total_cost"] == 0
    assert s["total_pnl"] == 50.0
    assert s["total_pnl_pct"] == 0
