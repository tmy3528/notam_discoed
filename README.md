# NOTAM Discord Notifier

指定した飛行場（初期値: **百里基地 `RJAH`**）の NOTAM を 1 時間ごとにチェックし、前回取得からの **「新規」** および **「内容・期間の更新」** だけを抽出して日本語に整形し、Discord Webhook へ通知する Python ツールです。

Python 3.11 以上の標準ライブラリのみで動作するため、追加パッケージのインストールなしですぐに動かせます。

---

## 1. フォルダ構成と各モジュールの役割

```text
notam-discord-notifier/
├── main.py                              # 直接実行エントリーポイント (`python main.py ...`)
├── config.example.json                  # 設定ファイルテンプレート
├── .env.example                         # Webhook URL・APIキー等の環境変数テンプレート
├── requirements.txt                     # 依存関係メモ（標準ライブラリのみで動作）
├── data/
│   └── state.json                       # 実行時に自動生成される状態・スナップショットファイル
├── samples/
│   ├── rjah_initial.json                # 動作確認用モックデータ（百里基地: 初回）
│   ├── rjah_updated.json                # 動作確認用モックデータ（百里基地: 新規・更新あり）
│   └── rjnh_initial.json                # 動作確認用モックデータ（浜松基地: 空港切替テスト用）
├── src/notam_notifier/
│   ├── models.py                        # NotamRecord / DiffItem / DiffResult データモデル
│   ├── config.py                        # 設定読み込み・環境変数反映・日本の基地/空港マスタ
│   ├── state.py                         # JSON状態管理（現在の監視空港・空港別スナップショット・アトミック保存）
│   ├── fetcher.py                       # NotamFetcher抽象IF + Mock/FAA API/汎用HTTP取得 + ICAO生NOTAMパーサー
│   ├── diff.py                          # 前回スナップショットとの差分検知（新規 / 期間更新 / 内容更新）
│   ├── formatter.py                     # 航空英語略語の日本語化・UTC→JST時刻変換・Discord Embed生成
│   ├── notifier.py                      # Discord Webhook送信（0件サイレント・429リトライ・10件分割送信・Dry-run）
│   └── cli.py                           # CLI（単発実行・1時間ループ・空港切替・ベースライン保存制御）
└── tests/
    └── test_notam_notifier.py           # 単体・結合テスト
```

---

## 2. クイックスタート（モックデータで動作確認）

1. 設定ファイルをコピーします（任意）:
   ```powershell
   Copy-Item config.example.json config.json
   Copy-Item .env.example .env
   ```

2. テストを実行します:
   ```powershell
   python -m unittest discover -s tests -v
   ```

3. 手動で「初回ベースライン保存 → 変更なしサイレント → 新規・更新通知（Dry-run）」を試します:
   ```powershell
   # 1回目: 初回ベースライン保存（通知スキップ）
   python main.py run --mock-file samples/rjah_initial.json --dry-run

   # 2回目: 同じデータ（差分0件のため完全サイレント）
   python main.py run --mock-file samples/rjah_initial.json --dry-run

   # 3回目: 更新・新規データあり（日本語整形されたDiscord Embedを標準出力に表示）
   python main.py run --mock-file samples/rjah_updated.json --dry-run
   ```

---

## 3. 監視対象空港の切り替えとベースライン制御

初期値は `RJAH`（百里基地）です。以下のいずれの方法でも切り替えられます。

- **CLIコマンドで切り替え（推奨）**:
  ```powershell
  # RJNH（浜松基地）へ切り替え、過去NOTAMを一斉通知せずベースラインのみ保存
  python main.py switch RJNH

  # 切り替え直後の取得分も通知したい場合
  python main.py switch RJNH --notify
  ```
- **CLI引数で一時指定**:
  ```powershell
  python main.py run --icao RJNK --baseline-only
  ```
- **`config.json` / 環境変数（`NOTAM_ICAO`）で指定**:
  `config.json` の `"icao": "RJNG"` を書き換えて実行すると自動で空港切り替えを検知し、`baseline_on_switch: true`（既定値）の場合は初回通知をスキップしてベースライン保存のみを行います。

現在の監視空港・スナップショット件数の確認:
```powershell
python main.py status
```

---

## 4. 定期実行（1時間ごと）

### 方法A: ローカルループ実行
```powershell
python main.py run --loop --interval 3600
```

### 方法B: Windows タスクスケジューラ / cron / GitHub Actions
1回だけチェックして終了するコマンドを1時間おきに呼び出します（状態は `data/state.json` に永続化されます）:
```powershell
python main.py run
```
cron 例（毎時0分）:
```cron
0 * * * * cd /path/to/notam-discord-notifier && /usr/bin/python3 main.py run >> logs/notam.log 2>&1
```

---

## 5. 外部NOTAMデータ取得元に関する確認ポイント（要確認・差し替え箇所）

`src/notam_notifier/fetcher.py` は `NotamFetcher` インターフェースで疎結合にしてあります。実運用に向けて、以下をご確認・設定してください。

1. **どの公式・外部データソースを使うか**
   - **FAA External NOTAM API（`source: "faa_api"`）**: 国際民間航空機関（ICAO）形式の日本飛行場NOTAMを取得可能ですが、利用には FAA API ポータルでのアプリ登録と `FAA_CLIENT_ID` / `FAA_CLIENT_SECRET` の発行が必要です。
   - **国土交通省 AIS JAPAN**: 原則ログイン・セッション認証が必要であり、利用規約や自動アクセス制限の確認が必要です。利用する場合は `NotamFetcher` を継承した専用Fetcher（またはログイン済み中継JSON）を差し込む構成になります。
   - **独自中継API / 既存スクレイパー（`source: "http_json"`）**: 別途用意したJSONまたはICAO生テキストを返すURL（`{icao}` 展開可）をそのまま接続できます。
2. **Discord Webhook URL の設定先**
   - `.env` の `DISCORD_WEBHOOK_URL`、または `config.json` の `discord_webhook_url`、または `--webhook-url` 引数に設定してください。
3. **通知対象と通知フォーマットの調整**
   - 現在は **新規（`【新規】`）・更新（`【更新】`）のみ** を通知し、**終了/失効（消滅）NOTAMは通知しない** 仕様です（必要であれば `diff.py` に `removed` 検知を追加可能です）。
   - 自衛隊基地特有の略語やローカルルール（例: 特定の訓練空域コードやRWY名称）を追記したい場合は、`src/notam_notifier/formatter.py` の `WORD_TRANSLATIONS` / `PHRASE_TRANSLATIONS` に追加するだけで反映されます。
