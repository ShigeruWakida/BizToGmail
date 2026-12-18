# BizToGmail Operations

本番（社内の常時起動 Linux ホスト）の運用手順と、障害時の一次切り分けメモです。

監視方針は [MONITORING.md](MONITORING.md) を参照してください。

## 現在の構成

- ホスト: 社内 LAN の Ubuntu 24.04 デスクトップ PC（2026-12-08 から）。モニターなしで動かしている
- サービス (systemd): `biztogmail.service`（Web UI、`127.0.0.1:8080`）、`biztogmail-worker.service`（IMAP IDLE・sweep・Gmail 送信の中継）
- DB: SQLite `/opt/biztogmail/state.db`
- 設定: `/opt/biztogmail/.env`（権限 600）
- Web UI: `https://biztogmail.<tailnet>.ts.net`（tailnet 内からのみ。`tailscale serve` で HTTPS）
- バックアップ: `/var/backups/biztogmail/state-*.db`（毎日 03:30、14 日保持）

## 日常確認

1. tailnet 内の端末で Web UI を開き、Google ログインできるか
2. 保存済みアカウント一覧が表示されるか
3. `systemctl is-active biztogmail biztogmail-worker` が両方 `active` か
4. 転送のエラーが続いていないか（[MONITORING.md](MONITORING.md)）

## よく使うコマンド（ホスト上）

```bash
# ログ
journalctl -u biztogmail-worker -f
journalctl -u biztogmail-worker -u biztogmail --since today

# 状態と再起動
systemctl status biztogmail biztogmail-worker
sudo systemctl restart biztogmail biztogmail-worker

# 更新（git pull と依存パッケージの入れ直し）
sudo bash /opt/biztogmail/scripts/setup-gce.sh
sudo systemctl restart biztogmail biztogmail-worker

# バックアップ
systemctl list-timers biztogmail-backup.timer
sudo ls /var/backups/biztogmail
```

バックアップからの復元: `sudo systemctl stop biztogmail-worker biztogmail` → バックアップを `/opt/biztogmail/state.db` へコピー（所有者 `biztogmail`）→ 起動。

## 障害時の見る順番

### 1. Web UI を開けない・ログインできない

- 開こうとしている端末が tailnet に参加しているか（`tailscale status`）
- ホストで `tailscale serve status` が `127.0.0.1:8080` を指しているか
- OAuth クライアントの JavaScript 生成元・リダイレクト URI が `https://<host>.<tailnet>.ts.net`（と `/auth/callback`）になっていて、`.env` の `GOOGLE_OIDC_REDIRECT_URI` と一致しているか
- `journalctl -u biztogmail` に `invalid_client`、`redirect_uri_mismatch`、`Missing OAuth state` が出ていないか

### 2. 受信したメールが Gmail に来ない

- `systemctl is-active biztogmail-worker`
- `journalctl -u biztogmail-worker` の `imap-idle ... connection failed` が続いていないか、`errors=` が 0 でないか
- POP/IMAP・SMTP のパスワードが変わっていないか（変わったら Web UI で更新）
- ホストのネットワーク（停電・工事のあと）

### 3. Gmail からの送信がされない（ラベル付きの下書きが残る）

- `journalctl -u biztogmail-worker | grep send-relay`
- 認証エラーが続く → Web UI で「Gmail 送信連携」をやり直す
- ラベル名が `社用送信/<Web UI に登録したアドレス>` と完全に一致しているか

## 典型的なログの見分け方

- `smtp-forward done imported=N skipped=N errors=0` → 転送は正常
- `imap-idle account_id=N connection failed ... retry in 30s` の直後に `connected` → 自動でつなぎ直した。問題ない
- `send-relay: sent draft=...` → 送信できた
- `send-relay: gmail error ... Read timed out` → Google との一時的な通信の失敗。次の確認で回復するなら問題ない
- `redirect_uri_mismatch` → OAuth クライアントのリダイレクト URI が不一致

## ローテーション時の注意

- `BIZTOGMAIL_SESSION_SECRET`: 変更後は全ユーザーが再ログイン
- `GOOGLE_OIDC_CLIENT_SECRET`: `.env` を更新して `sudo systemctl restart biztogmail`。そのあとログインを確認

## 別のホストへ移すとき

置き場所の制約: 会社のメールサーバー（Xserver）は国外の IP からの SMTP 認証を拒否する（`554 5.7.1 Client host rejected: Access denied`）。
2026-12-07 に GCE の us-west1 の VM で試したところ、IMAP はつながったが SMTP で拒否された。
クラウドに置く場合は国内の VPS などにし、必ず手順 2 の SMTP 確認を通してから切り替える。

重要: 二重転送を避けるため、古いホストの worker を止めてから `state.db`（転送済みの記録）を移し、そのあとで新しいホストの worker を起動する。2 台の worker を同時に動かさない。

1. 新しいホストを用意してセットアップする（Debian 12 / Ubuntu 24.04 で確認）:
   `sudo bash scripts/setup-gce.sh`（名前は GCE 用だが、中身は Debian 系で共通）。
   続けて `sudo tailscale up --hostname=biztogmail` と `sudo tailscale serve --bg 8080` を実行し、`.env` の OAuth 値を古いホストからコピーする。
   - デスクトップ PC の場合はスリープを止める: `sudo systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target`
   - 古いホストが tailnet に `biztogmail` の名前で残っていると、新しいホストは `biztogmail-1` になる。先に Tailscale の管理画面で古いホストを削除すれば、OAuth のリダイレクト URI を変えずに済む
2. 新しいホストから、全アカウントで会社の SMTP にログインして宛先（RCPT）まで通ることを確かめる（送信はせず RSET）。ここで拒否されるホストには移行しない
3. 古いホストで `sudo systemctl stop biztogmail-worker biztogmail` を実行し、`sudo sqlite3 /opt/biztogmail/state.db ".backup /tmp/state.db"` で写しを取る
4. 写しを新しいホストの `/opt/biztogmail/state.db` に置く（所有者 `biztogmail`、権限 600）
5. 起動: `sudo systemctl enable --now biztogmail.service biztogmail-worker.service`
6. 確認:
   - `journalctl -u biztogmail-worker -f` に `worker started` と各アカウントの `connected` が出て、エラーが続かない
   - Web UI でアカウント一覧が表示される
   - テスト転送: 会社アドレス宛に 1 通送り、Gmail に届く。既に転送済みの古いメールが再転送されていないこと
     （起動直後に何通か転送されるのは正常なことがある。転送は新しいものから `max_per_run` 件ずつなので、未転送で残っていた分が UID の飛び飛びに見える。`state.db` に記録の無い UID だけが転送されていれば重複ではない）
   - ラベル付きの下書きで送信テスト。Gmail 送信連携の同意（`/gmail/connect`）は、ホスト名が変わった場合はやり直す
   - `sudo systemctl start biztogmail-backup && sudo ls /var/backups/biztogmail`
7. 古いホストのサービスを無効にする: `sudo systemctl disable biztogmail biztogmail-worker`

## 経緯

- 2026-12-08: Cloud Run + Cloud Scheduler + Neon PostgreSQL から、社内の Ubuntu PC へ移行（Neon から `scripts/migrate_to_sqlite.py` で SQLite に移した）
- 2026-12-18: 旧構成の Cloud Run、Cloud Scheduler、GCE VM（と IAP 用ファイアウォール）を削除し、OAuth クライアントから Cloud Run の URI を外した。Neon の最終データは SQLite に写して、リポジトリの外に保管した。Neon のプロジェクトは Neon の管理画面から削除する
