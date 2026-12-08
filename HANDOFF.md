# 引き継ぎメモ: 常時起動 worker への移行 (2026-12-08 に切り替え完了)

2026-12-07 に一時停止した移行を、2026-12-08 に社内の Ubuntu PC で再開し、本番を切り替えた。
残っているのは旧構成の後片付けだけ。手順の詳細は [OPERATIONS.md](OPERATIONS.md) の cutover 手順を参照。

## 目的

- Gmail を唯一のメール置き場にしたまま、2027年1月の Gmail「他のアドレスから送信 (Send as)」廃止後も、BizToGmail に登録済みの @tecgihan.co.jp アカウントから送信できるようにする
- 受信の遅れ (日中10分 / 夜間2時間のポーリング) をなくし、数秒で Gmail に届くようにする
- Gmail への投入は今まで通り SMTP (Gmail の迷惑メール判定を効かせるため)

## 仕組み

- 送信: Gmail で下書きを書き、ラベル `社用送信/<会社アドレス>` を付ける (書き終えてから付ける) → worker が会社 SMTP で送信し、Gmail の送信済みに入れて下書きを消す。ラベルは「Gmail 送信連携」に同意すると worker が作る
- 受信: 登録済み 4 アカウント (s.wakida@ / development@ / eigyo@ / contact@、すべて IMAP) を IMAP IDLE で常時監視
- DB は常時起動ホスト上の SQLite。Web 画面は Tailscale 経由 (`https://biztogmail.tail562495.ts.net`、tailnet 内からのみ)

## 現在の状態 (2026-12-08)

| もの | 状態 |
|---|---|
| 本番 | **社内の Ubuntu 24.04 デスクトップ PC** で `biztogmail` / `biztogmail-worker` が稼働。スリープは無効化済み |
| 確認済み | 4 アカウントの SMTP ログイン + RCPT、IMAP IDLE 接続、受信の転送 (外部から送って約 1 分で Gmail に到着)、ラベル付き下書きからの送信 (日本語の入れ子ラベルで拾われ、送信済みが元のスレッドに入った)、毎日のバックアップ |
| Cloud Scheduler | `biztogmail-tick` / `biztogmail-tick-off` とも **PAUSED** (ロールバック用に残している) |
| Cloud Run / Neon | 残っているが使っていない。Neon は切り替え時点から更新されていない |
| GCE VM `biztogmail-vm` (us-west1-b) | 停止中 (TERMINATED)。Tailscale からは削除済み |
| OAuth クライアント | リダイレクト URI `https://biztogmail.tail562495.ts.net/auth/callback` を使用中。Cloud Run の URI も残っている |

## Ubuntu PC にした理由

米国 (us-west1) の GCE VM からは、Xserver の SMTP が `554 5.7.1 Client host rejected: Access denied` で拒否された。
Xserver の「SMTP認証の国外アクセス制限」(初期 ON、2025年11月からは国内にある海外クラウドも対象) が原因と推定。
社内回線の PC からは 4 アカウントとも通った。

## 残っている作業

1. 数日安定したら: Cloud Run サービス `biztogmail`、Cloud Scheduler 2 ジョブ、Neon プロジェクト (削除前にダンプを保管) を削除し、OAuth クライアントから Cloud Run のリダイレクト URI を消す
2. GCE VM `biztogmail-vm` と IAP 用ファイアウォール `allow-ssh-from-iap` を削除
3. README.md・MONITORING.md は旧構成 (Cloud Run) のままなので、旧構成を消すときに書き直す

切り戻し (1 の前なら可能): worker を止めて Cloud Scheduler を resume。Ubuntu PC で転送した分は Neon が知らないので数通重複しうる。

## 期限

Gmail の Send as 廃止は 2027年1月 (日付非公開)。廃止前から新しい送信の仕組みを少しずつ使い、慣れておく。
