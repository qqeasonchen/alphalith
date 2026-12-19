# ペーパートレード / 実盤（v1.0）

取引モジュールは既定で **ペーパートレード** 口座を使用します。ローカル SQLite に記帳し、
相場価格で約定させるため実資金のリスクはありません。実盤は `Broker` インタフェースまたは
`WebhookBroker` ゲートウェイ経由で接続し、フレームワークに券商の認証情報は含まれません。

## 口座と注文

- 口座：`cash`（現金）、`initial_cash`（初期資金）、ポジション、実現/含み損益。
- 注文種別：`market`（成行・スリッページあり）、`limit`（指値・約定しなければ `open` で待機、取消可能）。
- 状態：`filled`、`open`、`rejected`、`cancelled`。資金不足・ポジション上限・T+1・キルスイッチなどの
  業務拒否は理由付きで `rejected` として記録されます。

## 手数料と取引ルール

- 手数料：`commission_rate`（既定 0.0003）、最低 `min_commission`（既定 5 元）。
- 印紙税：A 株の売却時 0.05%（`stamp_duty_rate`）、名義変更料 0.001%（`transfer_fee_rate`）。
- スリッページ：`slippage_bps`（既定 5bp）。買いは上乗せ、売りは下乗せ。
- A 株の買いは 100 株単位。A 株の T+1 を適用（`enforce_t1`）。

## リスク管理

- `max_position_pct`：単一銘柄の評価額が口座資産に占める上限（既定 30%）。
- `max_daily_loss_pct`：当日の実現損失が初期資金の 5% を超えたら新規買いを拒否。
- `kill_switch`：オンにすると全買い注文を拒否。
- `stop_loss_pct` / `take_profit_pct`：`trade exits` が取得原価基準で損切り（8%）/利確（20%）を判定し売却。
- `trade_size_pct`：買いシグナル 1 回あたりの予算比率（既定 10%）。

## CLI チートシート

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

## 戦略シグナルの自動執行

`trade run` は内蔵テクニカル戦略（例：`ma_cross`）、マーケットのルール/プラグイン戦略、
`analyze`（7 層 AI 委員会、quick 深度、ジャーナル非保存）に対応します。売りシグナルは
売却可能なポジションを閉じ、買いシグナルは `trade_size_pct` の予算から株数を計算し、
売買単位とリスク上限を守ります。

## 実盤ブリッジ：WebhookBroker

`alphalith.trading.Broker.submit_order` / `cancel_order` を実装して任意の券商 SDK を包むか、
`WebhookBroker` で注文を自前ゲートウェイに JSON POST します：

```json
{
  "symbol": "600519.SS", "side": "buy", "quantity": 100,
  "order_type": "market", "limit_price": 0,
  "account": "default", "strategy": "ma_cross", "reason": "strategy buy signal"
}
```

ゲートウェイの応答例：

```json
{"ok": true, "order_id": "A123", "status": "filled",
 "filled_price": 1587.0, "filled_qty": 100, "fee": 5.0, "tax": 0}
```

任意ヘッダ `X-Alphalith-Secret` で認証できます。CLI 例：
`alphalith trade buy 600519 --qty 100 --broker-url http://127.0.0.1:9000/order`。

> 注意：実盤接続前にペーパートレードで戦略とリスク管理を十分に検証し、現地法令および
> 券商契約を遵守してください。
