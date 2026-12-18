# BizToGmail Monitoring

本番（社内の常時起動 Linux ホスト、2026-12-08 から）の監視メモです。
旧構成（Cloud Run・Cloud Scheduler）は 2026-12-18 に削除したので、Cloud Monitoring のアラートはもう使わない。

## 監視対象

- `biztogmail-worker.service`（IMAP IDLE、sweep、Gmail 送信の中継）
- `biztogmail.service`（Web UI）
- `biztogmail-backup.timer`（`state.db` の毎日のバックアップ）
- ホストそのもの（電源、ネットワーク、ディスク）

## まず見るべきシグナル

ログはすべて journald に出る（`.env` の `BIZTOGMAIL_LOG_STDOUT=1`）。

### 1. worker が動いているか

```bash
systemctl is-active biztogmail biztogmail-worker
systemctl show -p NRestarts --value biztogmail-worker   # 自動の再起動の回数
```

### 2. 転送のエラー

```bash
journalctl -u biztogmail-worker --since today | grep -E "ERROR|errors=[1-9]"
```

- `smtp-forward done imported=N skipped=N errors=N` の `errors` が 0 でない → 転送の失敗
- `scheduler failed account_id=...` → そのアカウントの処理が失敗した

### 3. IMAP IDLE の接続

- `imap-idle account_id=N connection failed ... retry in 30s` は、接続が切れて自動でつなぎ直している状態。
  直後に `connected` が出ていれば問題ない。全アカウントで同時に起きるときは、メールサーバー側の保守や回線の一時的な不調のことが多い
- `connected` に戻らずに失敗が続く → 回線、メールサーバー、パスワードの変更を疑う

### 4. Gmail 送信の中継

- `send-relay: sent draft=...` → 送信できた
- `send-relay: gmail error ... Gmail 認証に失敗しました: ... Read timed out` → Google の認証サーバーとの一時的な通信の失敗。次の確認で回復するなら問題ない
- 回復しない認証エラー（トークンの失効など）→ Web UI で「Gmail 送信連携」をやり直す
- ラベル `社用送信/...` を付けた下書きが Gmail に残り続けている → 送信が止まっている

### 5. バックアップ

```bash
systemctl list-timers biztogmail-backup.timer
journalctl -u biztogmail-backup --since -2d | grep -E "Finished|Failed"
```

## 止まったことに気づく方法

ホストごと止まると、ログには何も出ない。そのため、外部の死活監視サービス Healthchecks.io（https://healthchecks.io/）で見張っている（2026-12-18 から）。

- `/opt/biztogmail/.env` の `BIZTOGMAIL_HEARTBEAT_URL` に、Healthchecks.io の監視の項目「BizToGmail worker」の ping URL を入れてある。
  worker の sweep が 60 秒ごとにそこへアクセスする
- 項目の設定は、間隔（Period）2 分、猶予（Grace Time）10 分。最後のアクセスから約 12 分途絶えると、登録したメールアドレスに通知が届く。
  復旧すると、復旧の通知も届く
- 通知が来たら、PC の電源とネットワーク、`systemctl status biztogmail-worker` の順に確かめる
- アクセスに失敗すると、worker のログに `heartbeat failed` が出る（転送の処理は続く）
- PC を止めて作業するとき（OS の更新など）は、通知が来てもよいものとして扱うか、Healthchecks.io の画面で項目を一時停止（Pause）する
- 会社のアドレスに届いたはずのメールが Gmail に来ないことでも気づける

## 運用の手順

障害時の一次切り分けとコマンドは [OPERATIONS.md](OPERATIONS.md) を参照。
