# 引き継ぎメモ: 常時起動 worker への移行 (完了)

2026-12-08 に社内の Ubuntu PC へ切り替え、約 10 日間問題なく動いたので、2026-12-18 に旧構成を片付けた。
今の運用は [OPERATIONS.md](OPERATIONS.md) と [MONITORING.md](MONITORING.md) を参照。

## 目的 (達成済み)

- Gmail を唯一のメール置き場にしたまま、2027年1月の Gmail「他のアドレスから送信 (Send as)」廃止後も、BizToGmail に登録済みの @tecgihan.co.jp アカウントから送信できるようにする
- 受信の遅れ (日中10分 / 夜間2時間のポーリング) をなくし、数秒で Gmail に届くようにする
- Gmail への投入は今まで通り SMTP (Gmail の迷惑メール判定を効かせるため)

## 切り替え後 10 日間 (2026-12-08〜12-18) の様子

- worker は一度も止まらず、自動の再起動も 0 回
- 受信の転送は 1 日約 80〜150 通、転送のエラーは 0 件
- ラベル付きの下書きからの送信は 3 回とも成功
- 自動で回復したエラー: 12/11 深夜に IMAP の接続が 30 分ほどの間に何度か切れた (それぞれ 1 分以内につなぎ直した)。Google の認証サーバーとの一時的な通信の失敗が数回 (次の確認で回復)

## 片付けたもの (2026-12-18)

- Cloud Run サービス `biztogmail`、Cloud Scheduler `biztogmail-tick` / `biztogmail-tick-off`
- GCE VM `biztogmail-vm` (us-west1-b) と IAP 用ファイアウォール `allow-ssh-from-iap`
- OAuth クライアントの Cloud Run の URI (今は tailnet の URI だけ)
- Neon の最終データは SQLite に写して、リポジトリの外に保管した (パスワードを含む) うえで、Neon のプロジェクトを削除した

- Cloud Monitoring のアラートポリシー 2 つとその通知先、Container Registry (gcr.io) のイメージ
- リポジトリから、`/scheduler/tick`、PostgreSQL 対応、`migrate_to_sqlite.py`、Dockerfile、`monitoring/`、Cloud Run・GCE 向けの `scripts/*.ps1` を削除

GCP プロジェクト `biztogmail` には、OAuth クライアント (本番のログインと Gmail 送信連携に使う) と、Cloud Build のバケット `biztogmail_cloudbuild` (古いビルドのソース、約 5.7 MB) が残っている

## 期限

Gmail の Send as 廃止は 2027年1月 (日付非公開)。廃止前から新しい送信の仕組みを少しずつ使い、慣れておく。
