"""watchlist.py 自选股持久化测试（SQLite 落在 pytest 临时目录）。"""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from alphalith import watchlist as wl


# ── DB 路径隔离 ──
def test_db_path_uses_env():
    p = wl._db_path()
    assert p.name == "store.db"
    assert p == Path(os.environ["ALPHALITH_DB_PATH"]).expanduser().parent / "store.db"


# ── 列表 CRUD ──
def test_create_list_returns_id_and_is_idempotent():
    first = wl.create_list("  核心资产  ")
    assert first["name"] == "核心资产"
    assert isinstance(first["id"], int)
    again = wl.create_list("核心资产")
    assert again["id"] == first["id"]
    assert len(wl.list_lists()) == 1


def test_list_lists_orders_by_created_at():
    a = wl.create_list("A")
    b = wl.create_list("B")
    lists = wl.list_lists()
    assert [x["name"] for x in lists] == ["A", "B"]
    assert lists[0]["id"] == a["id"]
    assert lists[1]["id"] == b["id"]
    assert "created_at" in lists[0]


def test_rename_list_and_missing():
    lst = wl.create_list("旧名")
    assert wl.rename_list(lst["id"], "  新名  ") is True
    assert wl.list_lists()[0]["name"] == "新名"
    assert wl.rename_list(99999, "x") is False


def test_delete_list_cascades_items_and_missing():
    lst = wl.create_list("待删")
    wl.add_item(lst["id"], "600519")
    assert wl.delete_list(lst["id"]) is True
    assert wl.list_lists() == []
    assert wl.list_items(lst["id"]) == []
    assert wl.delete_list(lst["id"]) is False


# ── 标的 CRUD ──
def test_add_item_uppercases_and_lists_fields():
    lst = wl.create_list("L")
    r = wl.add_item(lst["id"], "600519.ss", name="贵州茅台", market="a_stock", notes="长线")
    assert r["symbol"] == "600519.SS"
    assert isinstance(r["id"], int)
    items = wl.list_items(lst["id"])
    assert len(items) == 1
    it = items[0]
    assert it["symbol"] == "600519.SS"
    assert it["name"] == "贵州茅台"
    assert it["market"] == "a_stock"
    assert it["notes"] == "长线"
    assert it["added_at"] > 0


def test_add_item_upsert_same_list_replaces():
    lst = wl.create_list("L")
    wl.add_item(lst["id"], "NVDA", notes="old")
    wl.add_item(lst["id"], "nvda", notes="new")
    items = wl.list_items(lst["id"])
    assert len(items) == 1
    assert items[0]["notes"] == "new"


def test_same_symbol_allowed_in_different_lists():
    a = wl.create_list("A")
    b = wl.create_list("B")
    wl.add_item(a["id"], "NVDA")
    wl.add_item(b["id"], "NVDA")
    assert len(wl.list_items(a["id"])) == 1
    assert len(wl.list_items(b["id"])) == 1


def test_remove_item_by_id_and_symbol():
    lst = wl.create_list("L")
    r = wl.add_item(lst["id"], "0700.HK")
    assert wl.remove_item(r["id"]) is True
    assert wl.remove_item(r["id"]) is False

    wl.add_item(lst["id"], "0700.HK")
    assert wl.remove_item_by_symbol(lst["id"], "0700.hk") is True
    assert wl.remove_item_by_symbol(lst["id"], "0700.hk") is False
    assert wl.list_items(lst["id"]) == []


def test_list_items_empty_for_unknown_list():
    assert wl.list_items(12345) == []


# ── 附带实时行情 ──
def test_get_items_with_quotes_enriches(monkeypatch):
    lst = wl.create_list("L")
    wl.add_item(lst["id"], "600519", name="old")

    def fake_load(symbol):
        return SimpleNamespace(quote=SimpleNamespace(
            price=1588.0, change_pct=1.25, prev_close=1568.0,
            name="贵州茅台", source="sina",
        ))

    monkeypatch.setattr("alphalith.data.load_market_data", fake_load)
    rows = wl.get_items_with_quotes(lst["id"])
    assert len(rows) == 1
    row = rows[0]
    assert row["price"] == 1588.0
    assert row["change_pct"] == 1.25
    assert row["prev_close"] == 1568.0
    assert row["name"] == "贵州茅台"
    assert row["source"] == "sina"


def test_get_items_with_quotes_fallback_on_error(monkeypatch):
    lst = wl.create_list("L")
    wl.add_item(lst["id"], "NVDA", name="英伟达")

    def boom(symbol):
        raise RuntimeError("network down")

    monkeypatch.setattr("alphalith.data.load_market_data", boom)
    rows = wl.get_items_with_quotes(lst["id"])
    assert rows[0]["price"] == 0
    assert rows[0]["change_pct"] == 0
    assert rows[0]["prev_close"] == 0
    assert rows[0]["source"] == "n/a"
    # 名称保留原值，不被空行情覆盖
    assert rows[0]["name"] == "英伟达"
