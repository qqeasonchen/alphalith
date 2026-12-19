# 模拟实盘交易（v1.0）

交易模块默认运行在**模拟盘（Paper Trading）**：本地 SQLite 记账、按行情价撮合，不触碰真实资金。
真实券商通过 `Broker` 接口或 `WebhookBroker` 网关接入，框架不内置任何券商密钥。

## 账户与订单

- 账户：`cash` 现金、`initial_cash` 初始资金、持仓、已实现/未实现盈亏。
- 订单类型：`market`（市价，含滑点）与 `limit`（限价，未触及则挂 `open`，可撤销）。
- 订单状态：`filled`、`open`、`rejected`、`cancelled`；业务拒绝（资金不足、仓位超限、T+1、熔断）会落一条 `rejected` 记录并写明原因。

## 费用与交易规则

- 佣金：`commission_rate`（默认 0.0003），单笔最低 `min_commission`（默认 5 元）。
- 印花税：A 股卖出 0.05%（`stamp_duty_rate`）；过户费 0.001%（`transfer_fee_rate`）。
- 滑点：`slippage_bps`（默认 5bp），买入价上浮、卖出价下调。
- A 股买入必须为 100 股整数倍；A 股启用 T+1（当日买入次日才可卖，`enforce_t1`）。

## 风控

- `max_position_pct`：单票市值占账户权益上限（默认 30%）。
- `max_daily_loss_pct`：单日已实现亏损超过初始资金 5% 后禁止新增买入。
- `kill_switch`：熔断开关，开启后拒绝一切买入。
- `stop_loss_pct` / `take_profit_pct`：`trade exits` 按成本价检查止损（默认 8%）与止盈（默认 20%）并自动下卖单。
- `trade_size_pct`：每次买入信号使用的预算占权益比例（默认 10%）。

## CLI 速查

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

## 策略信号自动下单

`trade run` 支持三类策略：内置技术策略（如 `ma_cross`）、策略市场规则/插件策略、以及 `analyze`（调用 7 层 13 节点 AI 委员会，quick 深度且不写决策日志）。卖出信号会清掉可用持仓；买入信号按 `trade_size_pct` 预算计算股数并遵守手数与风控。

## 接入真实券商：WebhookBroker

实现 `alphalith.trading.Broker` 的 `submit_order` / `cancel_order` 即可对接任意券商 SDK；
也可以使用 `WebhookBroker` 把订单以 JSON POST 到自建网关：

```json
{
  "symbol": "600519.SS", "side": "buy", "quantity": 100,
  "order_type": "market", "limit_price": 0,
  "account": "default", "strategy": "ma_cross", "reason": "策略信号买入"
}
```

网关应返回：

```json
{"ok": true, "order_id": "A123", "status": "filled",
 "filled_price": 1587.0, "filled_qty": 100, "fee": 5.0, "tax": 0}
```

可选请求头 `X-Alphalith-Secret` 用于网关鉴权。CLI 示例：`alphalith trade buy 600519 --qty 100 --broker-url http://127.0.0.1:9000/order`。

> 风险提示：实盘接入前请先在模拟盘充分验证策略与风控，并自行确保符合当地法律法规与券商协议。
