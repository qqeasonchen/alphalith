# Alphalith — 概要とクイックスタート

Alphalith は **外部依存ゼロ** のマルチエージェント LLM 投資調査フレームワークで、中国 A 株・
香港株・米国株をカバーします。v0.8 でストラテジーマーケット、v1.0 でペーパートレード実盤フレームと
多言語ドキュメントサイトを追加しました。

## v1.0 の新機能

- **ストラテジーマーケット（v0.8）**：内蔵テクニカル戦略 6 種 + コミュニティのルール戦略 6 種。
  ルール DSL、Python プラグイン、インストール/アンインストール、チェックサム付き入出力、
  評価、リモートインデックスに対応。
- **ペーパートレード（v1.0）**：SQLite 記帳の取引エンジン。成行/指値注文、手数料・印紙税・
  スリッページ、A 株 100 株単位と T+1、ポジション上限・日次損失上限・キルスイッチ、
  損切り/利確、戦略シグナルの自動発注を備えます。
- **コミュニティ戦略**：`alphalith-strategy/1` バンドル形式、SHA-256 検証、
  `ALPHALITH_MARKETPLACE_URL` によるリモートレジストリ。
- **実盤ブリッジ**：`Broker` インタフェースと `WebhookBroker`（HTTP JSON ゲートウェイ）。
  QMT / PTrade / IBKR / Futu など自前ゲートウェイに接続できます。
- **多言語ドキュメント**：簡体字中国語 / English / 日本語。`alphalith docs` で静的サイトを生成。

## インストール

```bash
pip install -e .
# 任意のデータソース
pip install -e ".[data]"
```

Python 3.10 以上。コアは標準ライブラリ（`urllib` / `sqlite3` / `http.server`）のみを使用します。

## クイックスタート

```bash
# 1) 単一銘柄の AI 調査（API Key が無ければ StubLLM にフォールバック）
alphalith analyze 600519 --depth quick --no-save

# 2) クロスマーケット比較
alphalith compare 600519 0700.HK NVDA --depth quick --json

# 3) マーケット：一覧 / 検索 / インストール / 評価
alphalith strategy list
alphalith strategy search 放量
alphalith strategy install golden_cross_volume
alphalith strategy rate golden_cross_volume --stars 5 --comment "安定"

# 4) マーケット戦略でバックテスト
alphalith backtest 600519 --days 90 --strategy golden_cross_volume

# 5) ペーパートレード：口座作成 → 発注 → 戦略自動取引 → サマリー
alphalith trade init --account demo --cash 100000
alphalith trade buy 600519 --qty 100 --account demo
alphalith trade run 600519 0700.HK --strategy golden_cross_volume --account demo
alphalith trade summary --account demo

# 6) 多言語ドキュメントサイトを生成
alphalith docs --output site
```

## 環境変数

- `DEEPSEEK_API_KEY` / `VOLCANO_API_KEY`：LLM 認証情報（未設定時は StubLLM）
- `ALPHALITH_DB_PATH`：SQLite のベースパス（`store.db` / `marketplace/` / `trading.db` を分離）
- `ALPHALITH_MARKET_DIR`：導入済み戦略の保存先（既定 `~/.alphalith/marketplace`）
- `ALPHALITH_MARKETPLACE_URL`：リモートのコミュニティ戦略インデックス URL
- `ALPHALITH_TRADE_DB_PATH`：ペーパートレード DB（既定 `~/.alphalith/trading.db`）

## 免責事項

Alphalith は研究・教育目的であり、投資助言ではありません。コミュニティ戦略は第三者の提供物です。
ルールまたはプラグインのコードを確認してから利用してください。ペーパートレードは実資金を
使いません。実盤接続前にゲートウェイとリスク管理を十分に検証してください。
