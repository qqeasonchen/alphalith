"""
Live Trading — v1.0 实盘交易框架（默认模拟盘 + 可插拔券商桥接）。

默认账户是 **模拟盘（Paper Trading）**：本地 SQLite 记账，按实时/最新行情撮合，
零真实资金风险。真实券商接入通过实现 ``Broker`` 接口（或直接用 ``WebhookBroker``
把订单 POST 到你自己的券商网关）完成——框架本身不内置任何真实券商密钥。

功能：
  - 账户：初始资金、现金、持仓、已实现/未实现盈亏、总资产与收益率
  - 订单：市价单 / 限价单，状态 filled / open / rejected / cancelled
  - 成本模型：佣金（万三，最低 5 元）、印花税（A 股卖出 0.05%）、过户费、滑点
  - 交易规则：A 股买入 100 股整数倍、T+1（当日买入次日才可卖）
  - 风控：单票仓位上限、单日最大亏损、熔断开关（禁止买入）、止损/止盈
  - 策略执行：回测策略 / 策略市场规则策略 / LLM 委员会（analyze）→ 自动下单
  - 券商桥接：Broker 抽象 + WebhookBroker（HTTP JSON 网关）

存储：默认 ~/.alphalith/trading.db，可用 ALPHALITH_TRADE_DB_PATH 覆盖；
若设置了 ALPHALITH_DB_PATH（测试隔离），则写到其同目录 trading.db。

零依赖：仅用标准库（sqlite3 + urllib）。
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Optional

from .market import Market, detect_market


# ────────────────────────────────────────────────────────────
# 配置
# ────────────────────────────────────────────────────────────
DEFAULT_INITIAL_CASH = 100_000.0

DEFAULT_CONFIG: dict[str, Any] = {
    "commission_rate": 0.0003,     # 佣金费率（双边）
    "min_commission": 5.0,         # 单笔最低佣金
    "stamp_duty_rate": 0.0005,     # 印花税（A 股卖出单边）
    "transfer_fee_rate": 0.00001,  # 过户费（A 股双边）
    "slippage_bps": 5.0,           # 滑点（基点，双边不利方向）
    "max_position_pct": 0.30,      # 单票市值占账户权益上限
    "max_daily_loss_pct": 0.05,    # 单日已实现亏损上限（占初始资金），超限禁止买入
    "stop_loss_pct": 0.08,         # 止损比例
    "take_profit_pct": 0.20,       # 止盈比例
    "trade_size_pct": 0.10,        # 每次买入信号的预算占权益比例
    "kill_switch": False,          # 熔断开关：开启后禁止任何买入
    "enforce_t1": True,            # A 股 T+1 限制
    "lot_size_a": 100,             # A 股最小买入单位
}

_PCT_KEYS = {
    "commission_rate", "stamp_duty_rate", "transfer_fee_rate", "max_position_pct",
    "max_daily_loss_pct", "stop_loss_pct", "take_profit_pct", "trade_size_pct",
}
_NONNEG_KEYS = {"min_commission", "slippage_bps"}
_INT_KEYS = {"lot_size_a"}
_BOOL_KEYS = {"kill_switch", "enforce_t1"}


def _db_path() -> Path:
    p = os.getenv("ALPHALITH_TRADE_DB_PATH")
    if p:
        return Path(p).expanduser()
    dbp = os.getenv("ALPHALITH_DB_PATH")
    if dbp:
        return Path(dbp).expanduser().parent / "trading.db"
    return Path.home() / ".alphalith" / "trading.db"


@contextmanager
def _tx():
    p = _db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p))
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS accounts (
                name TEXT PRIMARY KEY,
                cash REAL NOT NULL,
                initial_cash REAL NOT NULL,
                created_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS positions (
                account TEXT NOT NULL,
                symbol TEXT NOT NULL,
                quantity REAL NOT NULL DEFAULT 0,
                available_qty REAL NOT NULL DEFAULT 0,
                avg_cost REAL NOT NULL DEFAULT 0,
                realized_pnl REAL NOT NULL DEFAULT 0,
                last_price REAL NOT NULL DEFAULT 0,
                last_buy_date TEXT DEFAULT '',
                updated_at REAL NOT NULL DEFAULT 0,
                PRIMARY KEY (account, symbol)
            );
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                account TEXT NOT NULL,
                symbol TEXT NOT NULL,
                name TEXT DEFAULT '',
                side TEXT NOT NULL,
                quantity REAL NOT NULL,
                order_type TEXT NOT NULL DEFAULT 'market',
                limit_price REAL DEFAULT 0,
                status TEXT NOT NULL,
                filled_price REAL DEFAULT 0,
                filled_qty REAL DEFAULT 0,
                fee REAL DEFAULT 0,
                tax REAL DEFAULT 0,
                amount REAL DEFAULT 0,
                realized_pnl REAL DEFAULT 0,
                strategy TEXT DEFAULT '',
                reason TEXT DEFAULT '',
                trade_date TEXT DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL,
                note TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS meta (
                key TEXT PRIMARY KEY,
                value TEXT
            );
        """)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _today() -> str:
    return time.strftime("%Y-%m-%d")


def get_config() -> dict:
    with _tx() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key='config'").fetchone()
    cfg = dict(DEFAULT_CONFIG)
    if row and row["value"]:
        try:
            stored = json.loads(row["value"])
            if isinstance(stored, dict):
                for k, v in stored.items():
                    if k in cfg:
                        cfg[k] = v
        except ValueError:
            pass
    return cfg


def _validate_config_key(key: str, value: Any) -> Any:
    if key not in DEFAULT_CONFIG:
        raise ValueError(f"未知配置项：{key}（可用：{', '.join(DEFAULT_CONFIG)}）")
    if key in _BOOL_KEYS:
        if isinstance(value, bool):
            return value
        if value in (0, 1):
            return bool(value)
        if isinstance(value, str) and value.lower() in ("true", "1", "on", "yes", "false", "0", "off", "no"):
            return value.lower() in ("true", "1", "on", "yes")
        raise ValueError(f"{key} 必须是布尔值")
    if key in _INT_KEYS:
        try:
            iv = int(value)
        except (TypeError, ValueError):
            raise ValueError(f"{key} 必须是正整数")
        if iv <= 0:
            raise ValueError(f"{key} 必须大于 0")
        return iv
    try:
        fv = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} 必须是数字")
    if math.isnan(fv) or math.isinf(fv):
        raise ValueError(f"{key} 必须是有限数字")
    if key in _PCT_KEYS and not (0.0 <= fv <= 1.0):
        raise ValueError(f"{key} 必须在 0 到 1 之间")
    if key in _NONNEG_KEYS and fv < 0:
        raise ValueError(f"{key} 不能为负数")
    return fv


def set_config(**updates: Any) -> dict:
    cfg = get_config()
    for k, v in updates.items():
        cfg[k] = _validate_config_key(k, v)
    with _tx() as conn:
        conn.execute(
            "INSERT INTO meta(key, value) VALUES ('config', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (json.dumps(cfg, ensure_ascii=False),),
        )
    return cfg


# ────────────────────────────────────────────────────────────
# 账户
# ────────────────────────────────────────────────────────────
def _account_dict(row: sqlite3.Row) -> dict:
    return {
        "name": row["name"],
        "cash": round(float(row["cash"]), 2),
        "initial_cash": round(float(row["initial_cash"]), 2),
        "created_at": row["created_at"],
    }


def _ensure_account(conn: sqlite3.Connection, name: str) -> sqlite3.Row:
    row = conn.execute("SELECT * FROM accounts WHERE name=?", (name,)).fetchone()
    if row is None:
        now = time.time()
        conn.execute(
            "INSERT INTO accounts(name, cash, initial_cash, created_at) VALUES (?,?,?,?)",
            (name, DEFAULT_INITIAL_CASH, DEFAULT_INITIAL_CASH, now),
        )
        row = conn.execute("SELECT * FROM accounts WHERE name=?", (name,)).fetchone()
    return row


def create_account(name: str = "default", initial_cash: float = DEFAULT_INITIAL_CASH, reset: bool = False) -> dict:
    """创建/获取模拟账户；reset=True 时清空持仓与订单并重置资金。"""
    name = str(name or "").strip()
    if not name:
        raise ValueError("账户名不能为空")
    try:
        cash = float(initial_cash)
    except (TypeError, ValueError):
        raise ValueError("初始资金必须是数字")
    if cash <= 0:
        raise ValueError("初始资金必须大于 0")
    with _tx() as conn:
        existing = conn.execute("SELECT * FROM accounts WHERE name=?", (name,)).fetchone()
        if existing is not None:
            if not reset:
                return _account_dict(existing)
            conn.execute("DELETE FROM positions WHERE account=?", (name,))
            conn.execute("DELETE FROM orders WHERE account=?", (name,))
            conn.execute(
                "UPDATE accounts SET cash=?, initial_cash=?, created_at=? WHERE name=?",
                (cash, cash, time.time(), name),
            )
            return _account_dict(conn.execute("SELECT * FROM accounts WHERE name=?", (name,)).fetchone())
        now = time.time()
        conn.execute(
            "INSERT INTO accounts(name, cash, initial_cash, created_at) VALUES (?,?,?,?)",
            (name, cash, cash, now),
        )
        return _account_dict(conn.execute("SELECT * FROM accounts WHERE name=?", (name,)).fetchone())


def get_account(name: str = "default") -> dict:
    with _tx() as conn:
        return _account_dict(_ensure_account(conn, name))


def reset_account(name: str = "default", initial_cash: Optional[float] = None) -> dict:
    existing = get_account(name)
    cash = existing["initial_cash"] if initial_cash is None else initial_cash
    return create_account(name, initial_cash=cash, reset=True)


# ────────────────────────────────────────────────────────────
# 费用 / 价格 / 手数校验
# ────────────────────────────────────────────────────────────
def calc_fees(side: str, price: float, quantity: float, market: Any, cfg: Optional[dict] = None) -> tuple[float, float]:
    """计算交易费用，返回 (fee, tax)。fee=佣金+过户费，tax=印花税（仅 A 股卖出）。"""
    cfg = cfg or get_config()
    mkt = market.value if isinstance(market, Market) else str(market)
    notional = float(price) * float(quantity)
    commission = max(float(cfg["min_commission"]), notional * float(cfg["commission_rate"]))
    transfer = notional * float(cfg["transfer_fee_rate"]) if mkt == Market.A_STOCK.value else 0.0
    tax = notional * float(cfg["stamp_duty_rate"]) if (mkt == Market.A_STOCK.value and side == "sell") else 0.0
    return round(commission + transfer, 2), round(tax, 2)


def quote_price(symbol: str) -> Optional[float]:
    """从行情路由取最新价；失败返回 None（离线时走内置 fallback 基准价）。"""
    try:
        market, normalized = detect_market(symbol)
        from .data import _fetch_quote
        q = _fetch_quote(normalized, market)
        if q and q.price and q.price > 0:
            return float(q.price)
    except Exception:
        pass
    return None


def _resolve_price(symbol: str, price: Optional[float]) -> float:
    if price is not None:
        try:
            p = float(price)
        except (TypeError, ValueError):
            p = 0.0
        if p > 0 and not math.isnan(p):
            return p
    market, normalized = detect_market(symbol)
    from .data import _fetch_quote
    try:
        q = _fetch_quote(normalized, market)
        if q and q.price and q.price > 0:
            return float(q.price)
    except Exception:
        pass
    raise ValueError(f"无法获取 {symbol} 的行情价格")


def _check_lot(side: str, quantity: float, market: str, cfg: dict) -> None:
    if not isinstance(quantity, (int, float)) or isinstance(quantity, bool):
        raise ValueError("数量必须是数字")
    if math.isnan(quantity) or math.isinf(quantity) or quantity <= 0:
        raise ValueError("数量必须大于 0")
    if market == Market.A_STOCK.value:
        if not float(quantity).is_integer():
            raise ValueError("A 股数量必须为整数股")
        if side == "buy":
            lot = int(cfg.get("lot_size_a", 100))
            if int(quantity) % lot != 0:
                raise ValueError(f"A 股买入数量必须是 {lot} 的整数倍")


def _market_key(symbol: str) -> str:
    try:
        return detect_market(symbol)[0].value
    except Exception:
        return "us_stock"


# ────────────────────────────────────────────────────────────
# 订单 / 持仓
# ────────────────────────────────────────────────────────────
def _order_dict(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"],
        "account": row["account"],
        "symbol": row["symbol"],
        "name": row["name"],
        "side": row["side"],
        "quantity": row["quantity"],
        "order_type": row["order_type"],
        "limit_price": row["limit_price"],
        "status": row["status"],
        "price": row["filled_price"],
        "filled_price": row["filled_price"],
        "filled_qty": row["filled_qty"],
        "fee": row["fee"],
        "tax": row["tax"],
        "amount": row["amount"],
        "realized_pnl": row["realized_pnl"],
        "strategy": row["strategy"],
        "reason": row["reason"],
        "trade_date": row["trade_date"],
        "note": row["note"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _insert_order(
    conn: sqlite3.Connection,
    *,
    account: str,
    symbol: str,
    side: str,
    quantity: float,
    order_type: str,
    limit_price: float,
    status: str,
    filled_price: float = 0.0,
    filled_qty: float = 0.0,
    fee: float = 0.0,
    tax: float = 0.0,
    realized_pnl: float = 0.0,
    strategy: str = "",
    reason: str = "",
    trade_date: str = "",
    note: str = "",
    name: str = "",
) -> dict:
    now = time.time()
    amount = round((filled_price or 0.0) * (filled_qty or 0.0), 2)
    cur = conn.execute(
        """INSERT INTO orders(
               account, symbol, name, side, quantity, order_type, limit_price, status,
               filled_price, filled_qty, fee, tax, amount, realized_pnl, strategy,
               reason, trade_date, created_at, updated_at, note
           ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            account, symbol, name, side, quantity, order_type, limit_price, status,
            filled_price, filled_qty, fee, tax, amount, realized_pnl, strategy,
            reason, trade_date, now, now, note,
        ),
    )
    row = conn.execute("SELECT * FROM orders WHERE id=?", (cur.lastrowid,)).fetchone()
    return _order_dict(row)


def _settle(conn: sqlite3.Connection, account: str, trade_date: str) -> None:
    """T+1 结算：把更早日期买入的持仓可用数量恢复为总持仓。"""
    conn.execute(
        "UPDATE positions SET available_qty = quantity "
        "WHERE account=? AND last_buy_date != '' AND last_buy_date < ? AND available_qty < quantity",
        (account, trade_date),
    )


def settle(account: str = "default", trade_date: Optional[str] = None) -> None:
    with _tx() as conn:
        _settle(conn, account, trade_date or _today())


def _equity(conn: sqlite3.Connection, acc_row: sqlite3.Row, price_overrides: Optional[dict] = None) -> tuple[float, float]:
    """返回 (equity, market_value)；价格优先用 overrides，其次 last_price，最后 avg_cost。"""
    overrides = price_overrides or {}
    rows = conn.execute("SELECT * FROM positions WHERE account=?", (acc_row["name"],)).fetchall()
    mv = 0.0
    for r in rows:
        qty = float(r["quantity"] or 0)
        if qty <= 0:
            continue
        px = overrides.get(r["symbol"]) or r["last_price"] or r["avg_cost"]
        mv += qty * float(px)
    return float(acc_row["cash"]) + mv, mv


def place_order(
    account: str,
    symbol: str,
    side: str,
    quantity: float,
    *,
    price: Optional[float] = None,
    order_type: str = "market",
    limit_price: Optional[float] = None,
    strategy: str = "",
    reason: str = "",
    trade_date: Optional[str] = None,
    check_risk: bool = True,
) -> dict:
    """下单（模拟盘撮合）。

    业务拒绝（资金不足 / 仓位超限 / T+1 / 熔断等）会落一条 status=rejected 的订单并返回，
    不会抛异常；参数非法（side / 手数 / 无行情等）抛 ValueError。

    Args:
        price: 参考成交价（None=自动取行情）；同时作为限价单判断的当前市价
        order_type: market | limit
        limit_price: 限价单价格
    """
    side = str(side).lower()
    if side not in ("buy", "sell"):
        raise ValueError("side 必须是 buy 或 sell")
    order_type = str(order_type or "market").lower()
    if order_type not in ("market", "limit"):
        raise ValueError("order_type 必须是 market 或 limit")
    try:
        quantity = float(quantity)
    except (TypeError, ValueError):
        raise ValueError("数量必须是数字")
    market_enum, normalized = detect_market(symbol)
    mkt_key = market_enum.value
    cfg = get_config()
    _check_lot(side, quantity, mkt_key, cfg)
    date = trade_date or _today()

    with _tx() as conn:
        acc = _ensure_account(conn, account)
        _settle(conn, account, date)
        market_price = _resolve_price(normalized, price)
        slip = float(cfg["slippage_bps"]) / 10000.0

        if order_type == "market":
            fill_price = market_price * (1 + slip) if side == "buy" else market_price * (1 - slip)
            fill_price = round(fill_price, 4)
            open_now = True
            lim = 0.0
        else:
            if limit_price is None or float(limit_price) <= 0:
                raise ValueError("限价单必须提供大于 0 的 limit_price")
            lim = float(limit_price)
            if side == "buy":
                open_now = lim >= market_price
                fill_price = round(min(lim, market_price * (1 + slip)), 4)
            else:
                open_now = lim <= market_price
                fill_price = round(max(lim, market_price * (1 - slip)), 4)

        if not open_now:
            return _insert_order(
                conn, account=account, symbol=normalized, side=side, quantity=quantity,
                order_type=order_type, limit_price=lim, status="open",
                strategy=strategy, reason=reason, trade_date=date,
                note=f"限价 {lim} 未触及当前价 {market_price}",
            )

        # ── 买入校验 ──
        if side == "buy":
            if cfg["kill_switch"]:
                return _insert_order(
                    conn, account=account, symbol=normalized, side=side, quantity=quantity,
                    order_type=order_type, limit_price=lim, status="rejected",
                    strategy=strategy, reason=reason, trade_date=date,
                    note="熔断开关已开启，禁止买入",
                )
            if check_risk:
                equity, _ = _equity(conn, acc, {normalized: market_price})
                pos_row = conn.execute(
                    "SELECT * FROM positions WHERE account=? AND symbol=?", (account, normalized)
                ).fetchone()
                old_qty = float(pos_row["quantity"]) if pos_row else 0.0
                limit_pct = float(cfg["max_position_pct"])
                if limit_pct > 0 and (old_qty + quantity) * market_price > equity * limit_pct + 1e-6:
                    return _insert_order(
                        conn, account=account, symbol=normalized, side=side, quantity=quantity,
                        order_type=order_type, limit_price=lim, status="rejected",
                        strategy=strategy, reason=reason, trade_date=date,
                        note=f"超过单票仓位上限 {limit_pct:.0%}",
                    )
                max_loss_pct = float(cfg["max_daily_loss_pct"])
                if max_loss_pct > 0:
                    loss_today = conn.execute(
                        "SELECT COALESCE(SUM(realized_pnl), 0) AS s FROM orders "
                        "WHERE account=? AND trade_date=? AND side='sell' AND status='filled'",
                        (account, date),
                    ).fetchone()["s"]
                    if float(loss_today) <= -max_loss_pct * float(acc["initial_cash"]):
                        return _insert_order(
                            conn, account=account, symbol=normalized, side=side, quantity=quantity,
                            order_type=order_type, limit_price=lim, status="rejected",
                            strategy=strategy, reason=reason, trade_date=date,
                            note="触发单日最大亏损限制，禁止新增买入",
                        )
            fee, tax = calc_fees("buy", fill_price, quantity, mkt_key, cfg)
            cost = fill_price * quantity + fee + tax
            if float(acc["cash"]) + 1e-9 < cost:
                return _insert_order(
                    conn, account=account, symbol=normalized, side=side, quantity=quantity,
                    order_type=order_type, limit_price=lim, status="rejected",
                    strategy=strategy, reason=reason, trade_date=date,
                    note=f"资金不足：需要 {cost:,.2f}，可用 {acc['cash']:,.2f}",
                )
            new_cash = float(acc["cash"]) - cost
            pos = conn.execute(
                "SELECT * FROM positions WHERE account=? AND symbol=?", (account, normalized)
            ).fetchone()
            t1 = (mkt_key == Market.A_STOCK.value and bool(cfg["enforce_t1"]))
            if pos is None:
                conn.execute(
                    "INSERT INTO positions(account, symbol, quantity, available_qty, avg_cost, "
                    "realized_pnl, last_price, last_buy_date, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                    (account, normalized, quantity, 0.0 if t1 else quantity, fill_price,
                     0.0, fill_price, date, time.time()),
                )
            else:
                old_qty = float(pos["quantity"])
                old_avail = float(pos["available_qty"])
                if old_qty <= 0:
                    new_avg = fill_price
                    new_qty = quantity
                else:
                    new_qty = old_qty + quantity
                    new_avg = (old_qty * float(pos["avg_cost"]) + quantity * fill_price) / new_qty
                new_avail = old_avail + (0.0 if t1 else quantity)
                conn.execute(
                    "UPDATE positions SET quantity=?, available_qty=?, avg_cost=?, last_price=?, "
                    "last_buy_date=?, updated_at=? WHERE account=? AND symbol=?",
                    (new_qty, new_avail, new_avg, fill_price, date, time.time(), account, normalized),
                )
            conn.execute("UPDATE accounts SET cash=? WHERE name=?", (new_cash, account))
            return _insert_order(
                conn, account=account, symbol=normalized, side=side, quantity=quantity,
                order_type=order_type, limit_price=lim, status="filled",
                filled_price=fill_price, filled_qty=quantity, fee=fee, tax=tax,
                strategy=strategy, reason=reason, trade_date=date,
            )

        # ── 卖出校验 ──
        pos = conn.execute(
            "SELECT * FROM positions WHERE account=? AND symbol=?", (account, normalized)
        ).fetchone()
        if pos is None or float(pos["quantity"]) <= 0:
            return _insert_order(
                conn, account=account, symbol=normalized, side=side, quantity=quantity,
                order_type=order_type, limit_price=lim, status="rejected",
                strategy=strategy, reason=reason, trade_date=date, note="无持仓",
            )
        if quantity > float(pos["quantity"]) + 1e-9:
            return _insert_order(
                conn, account=account, symbol=normalized, side=side, quantity=quantity,
                order_type=order_type, limit_price=lim, status="rejected",
                strategy=strategy, reason=reason, trade_date=date,
                note=f"持仓不足：可卖 {pos['quantity']:g}，请求 {quantity:g}",
            )
        t1_active = (mkt_key == Market.A_STOCK.value and bool(cfg["enforce_t1"]))
        eff_available = float(pos["available_qty"]) if t1_active else float(pos["quantity"])
        if quantity > eff_available + 1e-9:
            note = "T+1 限制：当日买入股份不可卖出" if t1_active else (
                f"可用数量不足：可用 {eff_available:g}"
            )
            return _insert_order(
                conn, account=account, symbol=normalized, side=side, quantity=quantity,
                order_type=order_type, limit_price=lim, status="rejected",
                strategy=strategy, reason=reason, trade_date=date, note=note,
            )
        fee, tax = calc_fees("sell", fill_price, quantity, mkt_key, cfg)
        proceeds = fill_price * quantity - fee - tax
        realized = (fill_price - float(pos["avg_cost"])) * quantity - fee - tax
        new_qty = float(pos["quantity"]) - quantity
        if abs(new_qty) < 1e-9:
            new_qty = 0.0
        new_avail = max(0.0, eff_available - quantity)
        conn.execute(
            "UPDATE positions SET quantity=?, available_qty=?, avg_cost=?, realized_pnl=?, "
            "last_price=?, updated_at=? WHERE account=? AND symbol=?",
            (
                new_qty,
                new_avail,
                float(pos["avg_cost"]) if new_qty > 0 else 0.0,
                float(pos["realized_pnl"]) + realized,
                fill_price,
                time.time(),
                account,
                normalized,
            ),
        )
        conn.execute("UPDATE accounts SET cash=? WHERE name=?", (float(acc["cash"]) + proceeds, account))
        return _insert_order(
            conn, account=account, symbol=normalized, side=side, quantity=quantity,
            order_type=order_type, limit_price=lim, status="filled",
            filled_price=fill_price, filled_qty=quantity, fee=fee, tax=tax,
            realized_pnl=realized, strategy=strategy, reason=reason, trade_date=date,
        )


def cancel_order(account: str, order_id: int) -> bool:
    """撤销未成交的限价单；返回是否成功。"""
    with _tx() as conn:
        cur = conn.execute(
            "UPDATE orders SET status='cancelled', updated_at=? WHERE id=? AND account=? AND status='open'",
            (time.time(), order_id, account),
        )
        return cur.rowcount > 0


def get_orders(account: str = "default", limit: int = 50, status: Optional[str] = None) -> list[dict]:
    with _tx() as conn:
        _ensure_account(conn, account)
        if status:
            rows = conn.execute(
                "SELECT * FROM orders WHERE account=? AND status=? ORDER BY id DESC LIMIT ?",
                (account, status, int(limit)),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM orders WHERE account=? ORDER BY id DESC LIMIT ?",
                (account, int(limit)),
            ).fetchall()
        return [_order_dict(r) for r in rows]


def get_positions(account: str = "default", price_fn: Optional[Callable[[str], Optional[float]]] = None) -> list[dict]:
    """当前持仓（quantity > 0），可传入 price_fn 计算最新市值与浮动盈亏。"""
    with _tx() as conn:
        _ensure_account(conn, account)
        rows = conn.execute(
            "SELECT * FROM positions WHERE account=? ORDER BY symbol", (account,)
        ).fetchall()
    t1_cfg = bool(get_config()["enforce_t1"])
    out: list[dict] = []
    for r in rows:
        qty = float(r["quantity"])
        if qty <= 0:
            continue
        t1_active = t1_cfg and _market_key(r["symbol"]) == Market.A_STOCK.value
        available = float(r["available_qty"]) if t1_active else qty
        fallback = float(r["last_price"]) or float(r["avg_cost"])
        px = fallback
        if price_fn is not None:
            try:
                v = price_fn(r["symbol"])
                if v is not None and float(v) > 0:
                    px = float(v)
            except Exception:
                pass
        avg = float(r["avg_cost"])
        mv = qty * px
        upnl = (px - avg) * qty
        out.append({
            "symbol": r["symbol"],
            "quantity": qty,
            "available_qty": available,
            "avg_cost": round(avg, 4),
            "last_price": float(r["last_price"]),
            "price": round(px, 4),
            "market_value": round(mv, 2),
            "unrealized_pnl": round(upnl, 2),
            "unrealized_pnl_pct": round((px / avg - 1.0) * 100, 2) if avg else 0.0,
            "realized_pnl": round(float(r["realized_pnl"]), 2),
            "last_buy_date": r["last_buy_date"],
        })
    return out


def account_summary(account: str = "default", price_fn: Optional[Callable[[str], Optional[float]]] = None) -> dict:
    """账户汇总：现金、持仓市值、总权益、收益率、已实现/未实现盈亏。"""
    with _tx() as conn:
        acc = _ensure_account(conn, account)
        acc_d = _account_dict(acc)
        rows = conn.execute("SELECT * FROM positions WHERE account=?", (account,)).fetchall()
    positions: list[dict] = []
    market_value = 0.0
    unrealized = 0.0
    realized = 0.0
    for r in rows:
        realized += float(r["realized_pnl"])
        qty = float(r["quantity"])
        if qty <= 0:
            continue
        fallback = float(r["last_price"]) or float(r["avg_cost"])
        px = fallback
        if price_fn is not None:
            try:
                v = price_fn(r["symbol"])
                if v is not None and float(v) > 0:
                    px = float(v)
            except Exception:
                pass
        avg = float(r["avg_cost"])
        mv = qty * px
        upnl = (px - avg) * qty
        market_value += mv
        unrealized += upnl
        positions.append({
            "symbol": r["symbol"],
            "quantity": qty,
            "avg_cost": round(avg, 4),
            "price": round(px, 4),
            "market_value": round(mv, 2),
            "unrealized_pnl": round(upnl, 2),
        })
    cash = float(acc_d["cash"])
    equity = cash + market_value
    initial = float(acc_d["initial_cash"])
    return {
        "account": account,
        "cash": round(cash, 2),
        "initial_cash": round(initial, 2),
        "market_value": round(market_value, 2),
        "equity": round(equity, 2),
        "total_return_pct": round((equity / initial - 1.0) * 100, 2) if initial else 0.0,
        "realized_pnl": round(realized, 2),
        "unrealized_pnl": round(unrealized, 2),
        "position_count": len(positions),
        "positions": positions,
    }


# ────────────────────────────────────────────────────────────
# 止损 / 止盈 / 信号执行
# ────────────────────────────────────────────────────────────
def check_exits(
    account: str = "default",
    price_fn: Optional[Callable[[str], Optional[float]]] = None,
    auto: bool = True,
    trade_date: Optional[str] = None,
) -> list[dict]:
    """检查持仓是否触发止损/止盈；auto=True 时自动下卖单。"""
    cfg = get_config()
    sl = float(cfg["stop_loss_pct"])
    tp = float(cfg["take_profit_pct"])
    date = trade_date or _today()
    with _tx() as conn:
        _settle(conn, account, date)
    out: list[dict] = []
    for pos in get_positions(account, price_fn=price_fn):
        avg = float(pos["avg_cost"])
        px = float(pos["price"])
        if avg <= 0 or px <= 0:
            continue
        pnl_pct = px / avg - 1.0
        trigger = ""
        if sl > 0 and pnl_pct <= -sl:
            trigger = "stop_loss"
        elif tp > 0 and pnl_pct >= tp:
            trigger = "take_profit"
        if not trigger:
            continue
        qty = float(pos["available_qty"])
        entry = {
            "symbol": pos["symbol"],
            "action": "sell",
            "trigger": trigger,
            "price": px,
            "avg_cost": avg,
            "pnl_pct": round(pnl_pct * 100, 2),
            "quantity": qty,
            "executed": False,
            "order": None,
            "reason": "",
        }
        if qty <= 0:
            entry["reason"] = "T+1 限制：暂无可用股份"
            out.append(entry)
            continue
        if auto:
            order = place_order(
                account, pos["symbol"], "sell", qty, price=px,
                reason="止损" if trigger == "stop_loss" else "止盈",
                trade_date=date,
            )
            entry["order"] = order
            entry["executed"] = order["status"] == "filled"
            entry["reason"] = order.get("note", "")
        else:
            entry["reason"] = "触发止损" if trigger == "stop_loss" else "触发止盈"
        out.append(entry)
    return out


def execute_signal(
    account: str,
    symbol: str,
    action: str,
    confidence: float = 0.5,
    price: Optional[float] = None,
    strategy: str = "",
    trade_date: Optional[str] = None,
    check_risk: bool = True,
) -> dict:
    """把决策动作落到模拟盘：buy 按权益比例开仓，sell 清可用持仓，hold 不操作。"""
    action = str(action or "hold").lower()
    result = {
        "symbol": symbol,
        "action": action,
        "confidence": float(confidence or 0.0),
        "executed": False,
        "order": None,
        "reason": "",
    }
    if action not in ("buy", "sell"):
        result["reason"] = "信号为 hold，不交易"
        return result
    try:
        cfg = get_config()
        date = trade_date or _today()
        with _tx() as conn:
            _settle(conn, account, date)
        market_enum, normalized = detect_market(symbol)
        mkt_key = market_enum.value
        try:
            px = float(price) if price is not None and float(price) > 0 else _resolve_price(normalized, None)
        except Exception as e:
            result["reason"] = f"无法获取价格：{e}"
            return result
        if action == "buy":
            summary = account_summary(account)
            budget = float(summary["equity"]) * float(cfg["trade_size_pct"]) * 0.98
            if budget <= 0 or px <= 0:
                result["reason"] = "可用预算不足"
                return result
            if mkt_key == Market.A_STOCK.value:
                lot = int(cfg.get("lot_size_a", 100))
                qty = int(budget / px / lot) * lot
            else:
                qty = float(int(budget / px))
            if qty <= 0:
                result["reason"] = f"预算 {budget:,.2f} 不足买入最小单位（价格 {px:g}）"
                return result
            order = place_order(
                account, symbol, "buy", qty, price=px, strategy=strategy,
                reason=f"策略信号买入（置信度 {float(confidence or 0):.0%}）",
                trade_date=date, check_risk=check_risk,
            )
            result["order"] = order
            result["executed"] = order["status"] == "filled"
            result["reason"] = order["note"] if order["status"] == "rejected" else (
                "买入成交" if result["executed"] else "限价单已挂出"
            )
            return result
        # sell
        positions = {p["symbol"]: p for p in get_positions(account)}
        pos = positions.get(normalized)
        if pos is None:
            result["reason"] = "无持仓可卖"
            return result
        if float(pos["available_qty"]) <= 0:
            if mkt_key == Market.A_STOCK.value and bool(cfg["enforce_t1"]):
                result["reason"] = "T+1 限制：当日买入股份暂不可卖"
            else:
                result["reason"] = "无可用持仓可卖"
            return result
        order = place_order(
            account, symbol, "sell", float(pos["available_qty"]), price=px, strategy=strategy,
            reason=f"策略信号卖出（置信度 {float(confidence or 0):.0%}）",
            trade_date=date, check_risk=check_risk,
        )
        result["order"] = order
        result["executed"] = order["status"] == "filled"
        result["reason"] = order["note"] if order["status"] == "rejected" else (
            "卖出成交" if result["executed"] else "限价单已挂出"
        )
        return result
    except Exception as e:
        result["reason"] = f"{type(e).__name__}: {e}"
        return result


def decide_for_symbol(
    symbol: str,
    strategy: str = "ma_cross",
    days: int = 90,
    llm: Any = None,
) -> dict:
    """对单个标的产生交易信号：策略市场 / 回测策略 → (action, confidence, reason)。

    strategy="analyze" 时走 7 层 13 节点 AI 委员会（quick 深度，不落库）。
    """
    if strategy == "analyze":
        from .core import analyze
        d = analyze(symbol, depth="quick", persist=False)
        return {
            "action": str(d.action),
            "confidence": float(d.confidence or 0.0),
            "reason": str(getattr(d, "reasoning", "") or "")[:200],
        }
    from .marketplace import get_decide_fn
    from .data import load_history
    fn = get_decide_fn(strategy, llm=llm)
    bars = load_history(symbol, days=days)
    if not bars:
        return {"action": "hold", "confidence": 0.0, "reason": "无历史 K 线数据"}
    action, conf, reason = fn(bars)
    return {"action": str(action), "confidence": float(conf), "reason": str(reason)}


def run_signals(
    account: str = "default",
    symbols: Optional[list[str]] = None,
    strategy: str = "ma_cross",
    days: int = 90,
    price_fn: Optional[Callable[[str], Optional[float]]] = None,
    trade_date: Optional[str] = None,
    llm: Any = None,
) -> list[dict]:
    """批量产生信号并落单（模拟盘）。返回每个标的的决策与执行结果。"""
    results: list[dict] = []
    for sym in symbols or []:
        base = {"symbol": sym, "action": "hold", "confidence": 0.0,
                "signal_reason": "", "executed": False, "order": None, "reason": ""}
        try:
            sig = decide_for_symbol(sym, strategy=strategy, days=days, llm=llm)
        except Exception as e:
            base["reason"] = f"决策失败：{type(e).__name__}: {e}"
            results.append(base)
            continue
        base["action"] = sig["action"]
        base["confidence"] = sig["confidence"]
        base["signal_reason"] = sig["reason"]
        if sig["action"] not in ("buy", "sell"):
            base["reason"] = "信号为 hold，不交易"
            results.append(base)
            continue
        px: Optional[float] = None
        if price_fn is not None:
            try:
                px = price_fn(sym)
            except Exception:
                px = None
        res = execute_signal(
            account, sym, sig["action"], confidence=sig["confidence"],
            price=px, strategy=strategy, trade_date=trade_date,
        )
        base["executed"] = res["executed"]
        base["order"] = res["order"]
        base["reason"] = res["reason"]
        results.append(base)
    return results


# ────────────────────────────────────────────────────────────
# 券商桥接（实盘）
# ────────────────────────────────────────────────────────────
class Broker:
    """实盘券商适配器接口。接入真实券商时实现 submit_order / cancel_order。"""

    def submit_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        *,
        order_type: str = "market",
        limit_price: Optional[float] = None,
        strategy: str = "",
        reason: str = "",
        account: str = "default",
    ) -> dict:
        raise NotImplementedError

    def cancel_order(self, order_id: Any) -> bool:
        raise NotImplementedError


def _to_float(value: Any, default: float = 0.0) -> float:
    try:
        v = float(value)
        if math.isnan(v) or math.isinf(v):
            return default
        return v
    except (TypeError, ValueError):
        return default


class WebhookBroker(Broker):
    """通用 HTTP 券商桥接：把订单 POST 给用户自建的券商网关（QMT / PTrade / IBKR / Futu 等）。

    请求 JSON::

        {"symbol": "600519.SS", "side": "buy", "quantity": 100,
         "order_type": "market", "limit_price": 0, "account": "default",
         "strategy": "ma_cross", "reason": "..."}

    期望响应 JSON::

        {"ok": true, "order_id": "A123", "status": "filled",
         "filled_price": 1587.0, "filled_qty": 100, "fee": 5.0, "tax": 0}

    网络错误 / 非 JSON 响应都会归一化为 ``{"ok": False, "status": "rejected", "error": ...}``，
    不会抛异常。密钥通过请求头 ``X-Alphalith-Secret`` 传递。
    """

    def __init__(self, url: str, *, account: str = "default", secret: str = "", timeout: float = 10.0):
        url = str(url or "").strip()
        if not url:
            raise ValueError("WebhookBroker 需要非空 url")
        self.url = url
        self.account = account
        self.secret = secret
        self.timeout = timeout

    def submit_order(
        self,
        symbol: str,
        side: str,
        quantity: float,
        *,
        order_type: str = "market",
        limit_price: Optional[float] = None,
        strategy: str = "",
        reason: str = "",
        account: str = "default",
    ) -> dict:
        payload = {
            "symbol": symbol,
            "side": side,
            "quantity": quantity,
            "order_type": order_type,
            "limit_price": float(limit_price or 0.0),
            "account": account or self.account,
            "strategy": strategy,
            "reason": reason,
        }
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "alphalith-broker/1.0",
        }
        if self.secret:
            headers["X-Alphalith-Secret"] = self.secret
        req = urllib.request.Request(
            self.url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
            data = json.loads(raw) if raw.strip() else {}
        except Exception as e:
            return {"ok": False, "status": "rejected", "error": f"{type(e).__name__}: {e}", "payload": payload}
        if not isinstance(data, dict):
            return {"ok": False, "status": "rejected", "error": "网关响应不是 JSON 对象", "payload": payload}
        status = str(data.get("status") or ("filled" if data.get("ok", True) else "rejected"))
        ok = bool(data.get("ok", True)) and status not in ("rejected", "error", "failed")
        return {
            "ok": ok,
            "status": status,
            "order_id": data.get("order_id", ""),
            "filled_price": _to_float(data.get("filled_price")),
            "filled_qty": _to_float(data.get("filled_qty")),
            "fee": _to_float(data.get("fee")),
            "tax": _to_float(data.get("tax")),
            "message": str(data.get("message", data.get("error", ""))),
            "payload": payload,
        }

    def cancel_order(self, order_id: Any) -> bool:
        payload = {"action": "cancel", "order_id": order_id, "account": self.account}
        headers = {"Content-Type": "application/json", "User-Agent": "alphalith-broker/1.0"}
        if self.secret:
            headers["X-Alphalith-Secret"] = self.secret
        req = urllib.request.Request(
            self.url,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="ignore")
            data = json.loads(raw) if raw.strip() else {}
            return bool(isinstance(data, dict) and data.get("ok", False))
        except Exception:
            return False
