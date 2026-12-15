# 就活管理ツール

企業の選考状況（未応募・ES・面接・内定・落選）を一覧管理するHTMLツールです。Claude APIで企業情報を自動取得できます。

## 機能

- 企業名・業界・選考状況・メモの登録・編集・削除
- 検索・選考状況フィルター
- Claude APIによる企業概要・事業内容・就活の特徴の自動取得
- データはブラウザの localStorage に保存

## 使い方

### 1. プロキシを起動（AI機能を使う場合）

```bash
node 就活管理-proxy.js
```

### 2. HTMLを開く

`就活管理.html` をブラウザで開きます。

### 3. APIキーを設定

画面右上の「API設定」から [Anthropic](https://console.anthropic.com/) のAPIキーを入力してください。

## ファイル構成

| ファイル | 説明 |
|---------|------|
| `就活管理.html` | メインアプリ |
| `就活管理-proxy.js` | Claude API用ローカルプロキシ（ポート 3456） |

## 求人の自動通知（notify.py）

Indeed（Gmail に届く求人アラートメール）から求人を取得し、Claude が「自分に合うか」を判定して LINE に通知します。GitHub Actions（`.github/workflows/daily.yml`）で毎日 8:23（JST）予定で実行されます（GitHub 側の混雑で、夜まで遅れることがあります）。

求人の取得には、規約で許可された方法（公式の通知メールを自分の Gmail で読むなど）だけを使います。Wantedly は公式に公開された API がないため対象外にしています。

### 必要な GitHub Secrets

| 名前 | 内容 |
|------|------|
| `LINE_CHANNEL_TOKEN` | LINE Messaging API のチャネルアクセストークン |
| `LINE_USER_ID` | 通知先の LINE ユーザーID |
| `ANTHROPIC_API_KEY` | Claude API キー（AI判定に使用） |
| `GMAIL_CLIENT_ID` / `GMAIL_CLIENT_SECRET` / `GMAIL_REFRESH_TOKEN` | Gmail API（読み取り専用）の認証情報。下の手順で取得。未設定なら Indeed はスキップ |
| `GMAIL_QUERY`（任意・環境変数） | 読むメールの Gmail 検索条件。既定は `from:indeed newer_than:3d` |

### Indeed 求人アラートの準備（初回のみ）

Indeed のサイトには直接アクセスせず、Indeed 公式の求人アラートメールを自分の Gmail で受け取り、それを Gmail API（読み取り専用）で読みます。

1. **Indeed で求人アラートを作る**：jp.indeed.com で「AI インターン」「ビジネス インターン」など（勤務地: 東京）を検索し、「新着求人をメールで受け取る」を Gmail アドレスで登録する
2. **Google Cloud で OAuth クライアントを作る**：[Google Cloud Console](https://console.cloud.google.com/) でプロジェクトを作成 → 「Gmail API」を有効化 → 「OAuth 同意画面」を作成（対象: 外部、テストユーザーに自分の Gmail を追加）→ 「認証情報」で OAuth クライアント ID（種類: **デスクトップアプリ**）を作成し、JSON をダウンロード
3. **公開ステータスを「本番環境」にする**：「テスト」のままだとトークンが 7 日で失効します。本番にしても審査を受けなければ自分専用のまま使えます（許可画面に「確認されていないアプリ」と出るので「詳細」→「移動」で進む）
4. **リフレッシュトークンを取得**：
   ```powershell
   python gmail_auth.py ダウンロードしたJSONのパス
   ```
   表示された 3 つの値を GitHub Secrets に登録する。JSON ファイルはリポジトリに入れないこと
5. **確認**：Actions の「Run workflow」で mode に `gmail-test` を選んで実行し、ログに求人が出るか確認する

### テスト用の実行モード

Actions の「Run workflow」で mode を選べます（テストは LINE 通知・記録なし）。

| mode | 内容 |
|------|------|
| `normal` | 通常どおり実行（毎朝の定期実行と同じ） |
| `ai-test` | サンプル求人 1 件で AI 判定だけ行い、Claude API キーが使えるか確認 |
| `gmail-test` | Gmail から Indeed アラートを読み、取り出せた求人を表示 |

### 重複通知の防止

通知済み・AIが不適切と判定した求人は `seen_jobs.db` に記録され、次回以降は通知・再判定されません。Actions ではこのファイルをキャッシュで引き継ぎます。

### ローカルで試す

```powershell
pip install -r requirements.txt
$env:LINE_CHANNEL_TOKEN = "..."; $env:LINE_USER_ID = "..."; $env:ANTHROPIC_API_KEY = "..."
$env:GMAIL_CLIENT_ID = "..."; $env:GMAIL_CLIENT_SECRET = "..."; $env:GMAIL_REFRESH_TOKEN = "..."
python notify.py
```

## 注意

- APIキーはソースコードに含めず、ブラウザの設定画面から入力してください
- プロキシはローカル開発用です。本番公開時はサーバー側でAPIを呼び出す構成を推奨します

## 必要環境

- モダンブラウザ
- Node.js（AI機能・プロキシ利用時）
