# BizToGmail

会社メールを `POP3` または `IMAP` で取得して `SMTP` で Gmail へ転送し、Gmail で書いたメールを会社の SMTP から送信する、小規模な Python アプリです。  
Web UI は Google ログイン必須で、**ログイン中の Google アカウントの Gmail アドレス**を転送先として使います。

このリポジトリは、次のような用途を想定しています。

- 会社メールを Gmail 上で読み書きしたい
- Gmail 側の迷惑メール判定や検索性を活かしたい
- Gmail の「他のアドレスから送信」を使わずに、会社のアドレスで送信したい
- 少人数、または小規模運用で使いたい

## 特長

- 受信の転送は Gmail API ではなく **SMTP 転送方式**（Gmail の迷惑メール判定が効く）
- 受信元は `POP3` / `IMAP` の両対応。IMAP は **IMAP IDLE** で常時監視し、届いて数秒で転送する
- **Gmail からの送信**: 下書きにラベル `社用送信/<会社アドレス>` を付けると、会社の SMTP で送信し、Gmail の送信済みに入れる
- 転送先は Web UI で入力せず、**Google ログイン中ユーザーの Gmail**
- POP/IMAP パスワード、SMTP パスワードは **DB に直接保存**（Secret Manager も対応可）
- アカウント単位の**二重実行防止**と、アカウントごとの重複転送防止

## 構成

本番は、社内 LAN に置いた常時起動の Linux ホスト 1 台で動かしています（2026-12-08 から。Ubuntu 24.04）。

| もの | 役割 |
|---|---|
| `biztogmail-worker.service` | `python biztogmail.py worker`。IMAP IDLE、sweep（60 秒ごと）、Gmail 送信の中継 |
| `biztogmail.service` | Web UI / API（uvicorn、`127.0.0.1:8080`） |
| SQLite `/opt/biztogmail/state.db` | アカウント情報、転送済みメールの記録、排他ロック |
| `biztogmail-backup.timer` | `state.db` を毎日バックアップ（14 日保持） |
| Tailscale | Web UI を tailnet 内だけに HTTPS で公開（`tailscale serve`）。受信用のポートは開けない |

クラウドの VM に置かない理由: 会社のメールサーバー（Xserver）は国外の IP からの SMTP 認証を拒否するため、米国のクラウドからは転送も送信もできなかった。詳しくは [OPERATIONS.md](OPERATIONS.md)。

以前は Cloud Run + Cloud Scheduler + Neon PostgreSQL で動かしていた（2026-12-18 に片付け。経緯は [OPERATIONS.md](OPERATIONS.md)）。

## 動作の流れ

受信:

1. ユーザーが Web UI に Google ログインし、メールアカウントを登録する
2. worker が IMAP IDLE で新着を待つ（POP3 と取りこぼしは sweep が拾う。sweep は 60 秒ごとに動き、各アカウントの確認間隔が来たものだけを処理する）
3. 受信元サーバーからメールを取得し、SMTP で Gmail 宛に再送する
4. 処理済み情報を DB に保存し、必要に応じて元サーバーから削除する

送信:

1. Web UI の「Gmail 送信連携」で、Gmail の下書きの読み書きに同意する
2. Gmail で下書きを書き、書き終えてからラベル `社用送信/<会社アドレス>` を付ける
3. worker がその下書きを会社の SMTP で送信し、Gmail の送信済みに入れて下書きを消す

## リポジトリ構成

```text
.
├─ biztogmail_app/      アプリ本体（転送、IMAP IDLE、送信の中継、worker、DB）
├─ biztogmail_web/      FastAPI による Web UI / API
├─ scripts/             ホストのセットアップ、systemd ユニット、バックアップ、DB 移行
├─ tests/               unittest ベースの自動テスト
├─ OPERATIONS.md        運用手順
└─ MONITORING.md        監視
```

`monitoring/`、`scripts/*.ps1`（`create-gce-vm.ps1` を除く）は旧構成（Cloud Run）向けで、今は使っていない。

## 必要なもの

- 常時起動できる Debian 系 Linux ホスト（会社の SMTP に認証して送れるネットワークにあること）
- Tailscale のアカウント
- Google Cloud プロジェクトと Google OAuth クライアント（Web application）
- 受信元の POP3 または IMAP サーバーと、会社の SMTP サーバー

## Web UI でできること

- Google ログイン
- メールアカウントの追加・編集・削除
- `今すぐ実行`
- 定期確認の有効 / 無効
- POP3 / IMAP の選択
- 元サーバーへコピーを残すかどうか、指定日数経過後の元サーバー削除
- Gmail 送信連携の同意

## セットアップ

ホストで root として実行する:

```bash
sudo bash scripts/setup-gce.sh   # 名前は GCE 用だが、中身は Debian 系で共通
sudo tailscale up --hostname=biztogmail
sudo tailscale serve --bg 8080
```

`/opt/biztogmail/.env` に OAuth の値を入れ、サービスを起動する。既存の DB から移すときの手順と注意は [OPERATIONS.md](OPERATIONS.md) の cutover 手順を参照。

Google OAuth クライアントには、tailnet のホスト名を登録する:

- 承認済みの JavaScript 生成元: `https://<host>.<tailnet>.ts.net`
- 承認済みのリダイレクト URI: `https://<host>.<tailnet>.ts.net/auth/callback`

ローカル開発では `DATABASE_URL` 未設定で SQLite (`state.db`) を使う。

## Secret 管理

Web UI で入力した POP/IMAP パスワード、SMTP パスワードは **DB に直接保存** される。  
`BIZTOGMAIL_GCP_PROJECT` を設定すると Secret Manager にも対応するが、本番では使っていない（`BIZTOGMAIL_GCP_PROJECT=` で無効化）。

インフラ設定は `/opt/biztogmail/.env`（権限 600）に置く:

- `GOOGLE_OIDC_CLIENT_ID` / `GOOGLE_OIDC_CLIENT_SECRET` / `GOOGLE_OIDC_REDIRECT_URI`
- `BIZTOGMAIL_SESSION_SECRET`
- `BIZTOGMAIL_LOG_STDOUT=1`（ログを journald へ）
- `BIZTOGMAIL_GCP_PROJECT=`（空文字 = Secret Manager 無効）

## 監視・運用

- 監視: [MONITORING.md](MONITORING.md)
- 日常運用・障害切り分け: [OPERATIONS.md](OPERATIONS.md)

## セキュリティ上の注意

- `.env` と `state.db`（パスワードを含む）をコミットしない
- OAuth クライアント JSON を公開しない
- 実運用のパスワードや token を README に直書きしない
- `SESSION_SECRET` を変えたら再ログインが必要

## 既知の制限

- ホストが止まっている間（停電・ネットワーク工事など）は、受信の転送も送信も止まる。復旧後に sweep が未転送分を拾う
- 大規模分散運用向けの高度なジョブ制御は未実装

## 参考ドキュメント

- [OPERATIONS.md](OPERATIONS.md)
- [MONITORING.md](MONITORING.md)
- [PROGRESS.md](PROGRESS.md)

## ライセンス

MIT License
