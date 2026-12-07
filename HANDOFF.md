# 引き継ぎメモ: 常時起動 worker への移行 (2026-12-07 時点で一時停止中)

別の PC・別のセッションで再開するためのメモ。Claude Code で再開するときは「HANDOFF.md を読んで、常時起動 worker への移行を再開して」と頼めばよい。

## 目的

- Gmail を唯一のメール置き場にしたまま、2027年1月の Gmail「他のアドレスから送信 (Send as)」廃止後も、BizToGmail に登録済みの @tecgihan.co.jp アカウントから送信できるようにする
- 受信の遅れ (日中10分 / 夜間2時間のポーリング) をなくし、数秒で Gmail に届くようにする
- Gmail への投入は今まで通り SMTP (Gmail の迷惑メール判定を効かせるため)

## 決まっていること

- 送信: Gmail で下書きを書き、ラベル `社用送信/<会社アドレス>` を付ける → worker が会社 SMTP で送信し、Gmail の送信済みに入れて下書きを消す
- 受信: 登録済み 4 アカウント (s.wakida@ / development@ / eigyo@ / contact@、すべて IMAP) を IMAP IDLE で常時監視
- DB は常時起動マシン上の SQLite。Web 画面は Tailscale 経由 (HTTPS は `tailscale serve`)
- コードは main にマージ済み (PR #2)。テスト 117 件成功

## 現在の状態

| もの | 状態 |
|---|---|
| 本番 | **今まで通り Cloud Run + Cloud Scheduler + Neon で稼働中** (切り戻し済み) |
| Cloud Scheduler | `biztogmail-tick` / `biztogmail-tick-off` とも ENABLED |
| GCE VM `biztogmail-vm` (us-west1-b) | **停止中 (TERMINATED)**。セットアップ済み、Tailscale 参加済み (`biztogmail.tail562495.ts.net`)、DB 移行済み (古い) |
| OAuth 同意画面 | 本番環境に公開済み、`gmail.modify` スコープ追加済み、プライバシーポリシー = `PRIVACY.md` |
| OAuth クライアント | リダイレクト URI に `https://biztogmail.tail562495.ts.net/auth/callback` 追加済み (Cloud Run の URI も残っている) |
| Tailscale | アカウント作成済み、自宅 PC 参加済み |

## 一時停止した理由 (重要)

米国 (us-west1) の VM から Xserver の SMTP に接続すると
`554 5.7.1 Client host rejected: Access denied` で拒否された。
Xserver の「SMTP認証の国外アクセス制限」(初期 ON、2025年11月からは国内にある海外クラウドも対象) が原因と推定。
IMAP IDLE は 4 アカウントとも接続できた。転送は 0 件 (重複・取りこぼしなし)。

## 次に決めること: 常時起動マシンの置き場所

| 案 | 月額 | Xserver SMTP |
|---|---|---|
| 社内のラズパイ等 (検討中: 社内ハードウェアを探している) | 0円 | 社内回線なので確実に通る |
| 国内 VPS (Xserver VPS / ConoHa / さくら) | 約500〜900円 (未確認) | ほぼ確実 |
| GCE 東京リージョン | 約1,200〜1,500円 (未確認) | 不明 (要テスト) |
| Xserver の国外アクセス制限を OFF | 0円 | 通るが会社ドメイン全体のセキュリティが下がる (管理者判断) |

## 再開手順 (置き場所が決まったら)

1. マシンを用意 (Debian 系 Linux。Raspberry Pi OS 可)
2. `scripts/setup-gce.sh` を root で実行 (GCE 用の名前だが中身の大半は Debian 汎用: apt / venv / Tailscale / systemd / バックアップ。Raspberry Pi OS や VPS では未検証)
3. `tailscale up --hostname=biztogmail` → `tailscale serve --bg 8080`。ホスト名が変わる場合は OAuth クライアントのリダイレクト URI を追加
4. `/opt/biztogmail/.env` に OAuth の値を入れる (Cloud Run の環境変数 `GOOGLE_OIDC_CLIENT_ID` / `GOOGLE_OIDC_CLIENT_SECRET` からコピー、`GOOGLE_OIDC_REDIRECT_URI` は新ホスト名)
5. **先に**マシンから Xserver SMTP に送れることを確認 (例: worker を起動せずに 1 アカウントで SMTP ログインと RCPT まで試す)
6. 切り替え (OPERATIONS.md の cutover runbook):
   Cloud Scheduler 2 ジョブを pause → `scripts/migrate_to_sqlite.py --source <Neon の DATABASE_URL> --target /opt/biztogmail/state.db --force` (Neon は前回以降変わっているので必ず再移行) → `systemctl enable --now biztogmail biztogmail-worker` → `journalctl -u biztogmail-worker -f` で `Forwarded via SMTP` を確認
7. Web 画面で「Gmail 送信連携」→ 自分宛てにラベル付き下書きで送信テスト。確認項目: 日本語の入れ子ラベルで下書きが拾われるか、送信済みが同じスレッドに入るか
8. 安定したら: GCE VM `biztogmail-vm` と IAP 用ファイアウォール `allow-ssh-from-iap` を削除 (使わない場合)、しばらくして Cloud Run / Cloud Scheduler / Neon を削除

切り戻し: worker を止めて Cloud Scheduler を resume。VM 側で転送した分は Neon が知らないので数通重複しうる。

## 期限

Gmail の Send as 廃止は 2027年1月 (日付非公開)。それまでに切り替えが間に合わない場合のつなぎ: Gmail スマホアプリに会社アカウントを IMAP で追加すれば送信できる (Google 公式ヘルプ記載)。
