# BizToGmail Operations

クラウド運用時の確認手順と、障害時の一次切り分けメモです。

監視方針は [MONITORING.md](MONITORING.md) を参照してください。

## 常時起動ホストへの移行 (cutover) 手順

Cloud Run + Cloud Scheduler + Neon から、常時起動の Linux ホスト 1 台 (SQLite、worker、Tailscale 経由の Web UI) へ移す。
**2026-12-08 に社内の Ubuntu 24.04 デスクトップ PC へ移行済み。** 下の手順は、ホストを作り直すときのために残す。
下の「旧構成」以降は、旧構成を削除するまでロールバック用の記述として残す。

重要: 二重転送を避けるため、worker を起動する前に Cloud Scheduler を止める。`messages` (dedup キー) を移行し終えるまで worker を起動しない。

置き場所の制約: Xserver は国外の IP からの SMTP 認証を拒否する (`554 5.7.1 Client host rejected: Access denied`)。
2026-12-07 に GCE の us-west1 の VM で試したところ、IMAP はつながったが SMTP で拒否されたため、社内に置いた。
クラウドに置く場合は国内の VPS などにし、必ず手順 2 の SMTP 確認を通してから切り替える。

1. ホストを用意してセットアップする (Debian 12 / Ubuntu 24.04 で確認):
   `sudo bash scripts/setup-gce.sh` (名前は GCE 用だが、中身は Debian 系で共通)。
   続けて setup が表示する `sudo tailscale up --hostname=biztogmail` と `sudo tailscale serve --bg 8080` を実行し、`.env` の OAuth 値を埋める (Cloud Run の環境変数からコピー)。
   - デスクトップ PC の場合はスリープを止める: `sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target`
   - 古いホストが tailnet に `biztogmail` の名前で残っていると、新しいホストは `biztogmail-1` になる。先に Tailscale の管理画面で古いホストを削除すれば、OAuth のリダイレクト URI を変えずに済む
2. そのホストから、全アカウントで会社の SMTP にログインして宛先 (RCPT) まで通ることを確かめる (送信はせず RSET)。ここで拒否されるホストには移行しない
3. Cloud Scheduler を止める (Neon が更新されなくなる):
   ```powershell
   gcloud scheduler jobs pause biztogmail-tick     --location asia-northeast1 --project biztogmail
   gcloud scheduler jobs pause biztogmail-tick-off --location asia-northeast1 --project biztogmail
   ```
   実行中の tick が終わるまで 1〜2 分待つ。
4. DB 移行 (ホスト上。Neon の `DATABASE_URL` は Cloud Run の環境変数から取得):
   ```bash
   sudo -u biztogmail /opt/biztogmail/.venv/bin/python /opt/biztogmail/scripts/migrate_to_sqlite.py         --source "postgresql://USER:PASS@HOST/DB" --target /opt/biztogmail/state.db
   ```
   テーブルごとの件数 (source / target) が表示され、1 つでも違えば終了コード 1。`account_execution_locks` はコピーしない。
   再実行は `--force` (移行先を空にして入れ直す。結果は同じに収束)。
5. 起動: `sudo systemctl enable --now biztogmail.service biztogmail-worker.service`
6. 確認:
   - `journalctl -u biztogmail-worker -f` に `worker started` が出て、sweep / IDLE のエラーが続かない
   - tailnet 内の端末で `https://<host>.<tailnet>.ts.net` を開き、アカウント一覧が Neon と同じ件数で表示される
   - テスト転送: 会社アドレス宛に 1 通送り、Gmail に届く。既に転送済みの古いメールが再転送されていないこと
     (起動直後に何通か転送されるのは正常なことがある。転送は新しいものから `max_per_run` 件ずつなので、旧構成で残っていた未転送分が UID の飛び飛びに見える。`state.db` に記録の無い UID だけが転送されていれば重複ではない)
   - `systemctl list-timers biztogmail-backup.timer` と `sudo systemctl start biztogmail-backup && ls /var/backups/biztogmail`
7. Google OAuth: Cloud Console の OAuth クライアントに承認済みリダイレクト URI `https://<host>.<tailnet>.ts.net/auth/callback` を追加し (JavaScript 生成元も)、`.env` の `GOOGLE_OIDC_REDIRECT_URI` と一致させて `sudo systemctl restart biztogmail`。Gmail 送信リレー用の同意 (`/gmail/connect`) もこのホスト名で行う
8. 数日問題がなければ旧構成を削除: Cloud Run サービス `biztogmail`、Scheduler ジョブ 2 本、Neon プロジェクト (削除前に Neon のダンプを保管)。旧 OAuth リダイレクト URI も消す

ロールバック (手順 8 より前なら可能):
```bash
sudo systemctl stop biztogmail-worker biztogmail   # ホスト側を先に止める
```
```powershell
gcloud scheduler jobs resume biztogmail-tick     --location asia-northeast1 --project biztogmail
gcloud scheduler jobs resume biztogmail-tick-off --location asia-northeast1 --project biztogmail
```
Neon は手順 3 の時点から更新されていない。ホスト稼働中に転送された分は Neon の dedup に無いので、戻すと数通の再転送が起きうる。気になる場合はホストの `state.db` から逆方向に移行するか、再転送を許容する。

ホスト運用:
- ログ: `journalctl -u biztogmail-worker -u biztogmail`
- 更新: `sudo BIZTOGMAIL_BRANCH=main bash /opt/biztogmail/scripts/setup-gce.sh` のあと両サービスを restart
- バックアップ: `/var/backups/biztogmail/state-*.db` (毎日 03:30、14 日保持)。復元はサービス停止後に `state.db` へコピー
- 社内の停電・ネットワーク工事の間は受信の転送も送信も止まる。復旧後は sweep が未転送分を拾う

## 旧構成 (Cloud Run。2026-12-08 から停止中、削除まではロールバック用)

以下は旧構成の記述。Cloud Scheduler の 2 ジョブは PAUSED。
- Project: `biztogmail`
- Region: `asia-northeast1`
- Cloud Run service: `biztogmail`
- Cloud Scheduler job: `biztogmail-tick`
- Cloud SQL instance: `biztogmail-db`
- Web URL: `https://biztogmail-29155682529.asia-northeast1.run.app`

## 日常確認
1. Web にアクセスして Google ログインできるか確認
2. 保存済みアカウント一覧が表示されるか確認
3. 必要なら `今すぐ実行` を 1 回試す
4. Cloud Scheduler が有効か確認
5. Cloud Run / Cloud SQL の障害通知が出ていないか確認

## よく使うコマンド

### Cloud Run の最新ログ
```powershell
gcloud logging read "resource.type=cloud_run_revision AND resource.labels.service_name=biztogmail" --project biztogmail --limit 50 --format json
```

### Cloud Scheduler ジョブ確認
```powershell
gcloud scheduler jobs describe biztogmail-tick --location asia-northeast1
```

### Cloud Scheduler を手動実行
```powershell
gcloud scheduler jobs run biztogmail-tick --location asia-northeast1
```

### Cloud SQL インスタンス確認
```powershell
gcloud sql instances describe biztogmail-db --project biztogmail
```

### Cloud Run サービス確認
```powershell
gcloud run services describe biztogmail --region asia-northeast1 --project biztogmail
```

### まとめて確認
```powershell
.\scripts\check-cloud-ops.ps1
```

### 監視ポリシー作成
```powershell
.\scripts\create-alert-policies.ps1
```

## 障害時の見る順番

### 1. ログインできない
確認点:
- Google アカウントが OAuth 同意画面のテストユーザーに入っているか
- OAuth クライアントの JavaScript 生成元と redirect URI が現在の Cloud Run URL と一致しているか
- Cloud Run ログに `invalid_client`, `redirect_uri_mismatch`, `Missing OAuth state` が出ていないか

まず見るもの:
- Cloud Run ログ
- Google Cloud Console の OAuth クライアント設定

### 2. 保存済みアカウントが表示されない
確認点:
- ログイン中 Google アカウントが期待どおりか
- `POST /accounts` が Cloud Run に届いているか
- Cloud SQL に接続できているか

まず見るもの:
- Cloud Run ログ
- Cloud SQL 接続設定

### 3. `今すぐ実行` が失敗する
確認点:
- Secret Manager 権限
- Cloud SQL 接続
- POP/IMAP / SMTP 認証
- 対象メールが存在するか

まず見るもの:
- Cloud Run ログ
- Secret Manager secret の存在
- 失敗時メッセージ

### 4. 定期実行が動かない
確認点:
- Cloud Scheduler `biztogmail-tick` が `ENABLED` か
- `X-Scheduler-Token` が Cloud Run 側と一致しているか
- Cloud Run 側で `/scheduler/tick` が `200` になっているか

まず見るもの:
- `gcloud scheduler jobs describe biztogmail-tick --location asia-northeast1`
- Cloud Run ログの `POST /scheduler/tick`

## 典型的なログの見分け方
- `POST /scheduler/tick HTTP/1.1" 200 OK`
  - 定期実行の認証と到達は成功
- `POST /scheduler/tick HTTP/1.1" 401 Unauthorized`
  - scheduler token 不一致
- `secretmanager.versions.access`
  - Secret Manager 権限や secret 参照設定を確認
- `InvalidClientError`
  - Google OIDC client secret や OAuth クライアント設定を確認
- `redirect_uri_mismatch`
  - OAuth クライアントの redirect URI が不一致

## Secret 一覧
- `biztogmail-session-secret`
- `biztogmail-scheduler-token`
- `biztogmail-google-oidc-client-secret`
- `biztogmail-database-url`
- 各メールアカウント用 POP/IMAP secret
- 各メールアカウント用 SMTP secret

## ローテーション時の注意
- `BIZTOGMAIL_SESSION_SECRET`
  - 変更後は全ユーザー再ログイン
- `BIZTOGMAIL_SCHEDULER_TOKEN`
  - 変更後は Cloud Scheduler ジョブ設定も更新必須
- `DATABASE_URL`
  - DB パスワード変更後は Cloud SQL 側ユーザー更新も必要
- `GOOGLE_OIDC_CLIENT_SECRET`
  - 変更後は Cloud Run 再デプロイ後にログイン確認

## バックアップ
- Cloud SQL の自動バックアップを有効化しておく
- 必要なら手動バックアップ:
```powershell
gcloud sql backups create --instance=biztogmail-db --project biztogmail
```

## メモ
- Cloud Run の revision が増えるのは異常ではありません
- `scripts/deploy-cloud-run.ps1` は secret 更新のため複数 revision を作ります
- 最後の revision が有効です
