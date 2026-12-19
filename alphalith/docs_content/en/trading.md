# Paper & Live Trading (v1.0)

The trading module runs on a **paper trading** account by default: local SQLite accounting filled
against market quotes, with no real capital at risk. Live brokers connect through the `Broker`
interface or the `WebhookBroker` gateway; no broker credentials ship with the framework.

## Accounts and orders

- Accounts track `cash`, `initial_cash`, positions and realized/unrealized P&L.
- Order types: `market` (with slippage) and `limit` (rests as `open` if not marketable, cancellable).
- Order statuses: `filled`, `open`, `rejected`, `cancelled`. Business rejections (insufficient cash,
  position cap, T+1, kill switch) are recorded as `rejected` with a human-readable reason.

## Fees and trading rules

- Commission: `commission_rate` (default 0.0003), minimum `min_commission` (default 5 CNY).
- Stamp duty: 0.05% on A-share sells (`stamp_duty_rate`); transfer fee 0.001% (`transfer_fee_rate`).
- Slippage: `slippage_bps` (default 5bp) applied adversely to both sides.
- A-share buys must be multiples of 100 shares; A-share T+1 is enforced (`enforce_t1`).

## Risk controls

- `max_position_pct`: max single-symbol value as a share of account equity (default 30%).
- `max_daily_loss_pct`: block new buys after realized daily loss exceeds 5% of initial cash.
- `kill_switch`: when on, rejects every buy.
- `stop_loss_pct` / `take_profit_pct`: `trade exits` checks cost-based stops (8% / 20%) and sells.
- `trade_size_pct`: budget share of equity used per buy signal (default 10%).

## CLI cheat sheet

```bash
alphalith trade init --account demo --cash 100000
alphalith trade summary --account demo --json
alphalith trade buy 600519 --qty 100 --account demo
alphalith trade sell 600519 --qty 100 --account demo
alphalith trade orders --account demo
alphalith trade positions --account demo
alphalith trade run 600519 0700.HK --strategy golden_cross_volume --account demo
alphalith trade run 600519 --strategy analyze --account demo
alphalith trade exits --account demo
alphalith trade kill on
alphalith trade config --set max_position_pct=0.2 --set kill_switch=false
```

## Executing strategy signals

`trade run` supports built-in technical strategies (e.g. `ma_cross`), marketplace rule/plugin
strategies, and `analyze` (the 7-layer AI council in quick depth, not persisted to the journal).
Sell signals close available shares; buy signals size orders from `trade_size_pct` equity budget
while respecting lot sizes and risk limits.

## Live broker bridge: WebhookBroker

Implement `alphalith.trading.Broker.submit_order` / `cancel_order` to wrap any broker SDK, or use
`WebhookBroker` to POST orders as JSON to your own gateway:

```json
{
  "symbol": "600519.SS", "side": "buy", "quantity": 100,
  "order_type": "market", "limit_price": 0,
  "account": "default", "strategy": "ma_cross", "reason": "strategy buy signal"
}
```

The gateway should answer:

```json
{"ok": true, "order_id": "A123", "status": "filled",
 "filled_price": 1587.0, "filled_qty": 100, "fee": 5.0, "tax": 0}
```

An optional `X-Alphalith-Secret` header authenticates the gateway. CLI example:
`alphalith trade buy 600519 --qty 100 --broker-url http://127.0.0.1:9000/order`.

> Risk note: validate strategies and risk limits thoroughly in paper mode before connecting a
> live broker, and make sure you comply with local regulations and your broker agreement.
