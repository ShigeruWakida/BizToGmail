# BizToGmail プライバシーポリシー / Privacy Policy

BizToGmail は、利用者本人が自分のために運用する、会社のメールと Gmail の中継ツールです。

## 取得する情報と使い道

- **Google アカウントのメールアドレス・名前**（OpenID Connect）: Web 画面へのログインと、転送先の Gmail アドレスの決定にだけ使います。
- **Gmail へのアクセス**（`https://www.googleapis.com/auth/gmail.modify`）: 次の操作にだけ使います。
  - 利用者が `社用送信/...` ラベルを付けた下書きを読み、会社のメールサーバーから送信する
  - 送信したメールのコピーを「送信済み」に保存し、その下書きを削除する
  - 送信ラベルの作成と、送信失敗の通知メールを受信トレイに入れること
  - それ以外のメールを読む、検索する、変更することはしません。
- **会社のメールアカウントの接続情報**（サーバー名、ユーザー名、パスワード）: 会社のメールを受信して Gmail に転送するためと、送信のためにだけ使います。

## 保存と共有

- 上記の情報と Gmail の更新トークンは、利用者が管理するサーバー上のデータベースにだけ保存します。
- 第三者に提供・販売することはありません。広告や分析には使いません。
- Google API から受け取った情報の使用と他のアプリへの転送は、[Google API サービスのユーザーデータに関するポリシー](https://developers.google.com/terms/api-services-user-data-policy)（限定使用の要件を含む）に従います。

## 削除

- Web 画面でアカウントを削除すると、その接続情報は削除されます。
- Google アカウントの「サードパーティのアクセス」（https://myaccount.google.com/connections）から BizToGmail のアクセスをいつでも取り消せます。

## English summary

BizToGmail is a self-hosted relay between a company mailbox and the operator's own Gmail. It uses the Google account email for login, and the `gmail.modify` scope only to send drafts the user explicitly labels, file the sent copy, delete those drafts, create its labels, and insert failure notices. Data stays on the operator's server, is never sold or shared, and Google user data is handled in accordance with the Google API Services User Data Policy, including the Limited Use requirements. Access can be revoked at https://myaccount.google.com/connections.
