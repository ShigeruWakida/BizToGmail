from __future__ import annotations

import smtplib
import threading
import time
from email.message import EmailMessage
from email.parser import BytesParser
from email.policy import default as default_policy
from typing import Callable

from . import relay_state as rs
from .accounts import list_saved_accounts
from .db import connect
from .gmail_api import LABEL_PARENT, DraftContent, GmailApiError, GmailClient
from .logging_utils import RunLogger
from .outbound import Outbound, prepare_outbound
from .secrets import resolve_account_smtp_password
from .smtp_client import SmtpPreSendError, send_message_via_smtp

POLL_INTERVAL_SECONDS = 15
MAX_ATTEMPTS = 5
SETTLE_SECONDS = 60

SmtpSend = Callable[[dict, Outbound], dict]
GmailFactory = Callable[[str], GmailClient]


def label_name(account_email: str) -> str:
    return f"{LABEL_PARENT}/{account_email}"


def send_via_account_smtp(account: dict, outbound: Outbound) -> dict:
    return send_message_via_smtp(
        smtp_host=account["smtp_host"],
        smtp_port=account["smtp_port"],
        use_ssl=account["smtp_use_ssl"],
        username=account.get("smtp_username") or account["email"],
        password=resolve_account_smtp_password(account),
        envelope_from=outbound.envelope_from,
        rcpts=list(outbound.rcpts),
        raw_bytes=outbound.smtp_bytes,
    )


def classify_send_error(exc: Exception) -> str:
    """送信失敗の次の状態。「届いていない」と言い切れるものだけ retry / failed にする。"""
    if isinstance(exc, SmtpPreSendError):
        return rs.RETRY
    if isinstance(exc, (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused, smtplib.SMTPDataError)):
        return rs.FAILED
    return rs.AMBIGUOUS


class SendRelay:
    def __init__(self, *, logger: RunLogger, gmail_factory: GmailFactory | None = None, smtp_send: SmtpSend | None = None,
                 clock: Callable[[], float] = time.time):
        self.logger = logger
        self.gmail_factory = gmail_factory or GmailClient
        self.smtp_send = smtp_send or send_via_account_smtp
        self._clock = clock
        self._label_ids: dict[tuple[str, str], str] = {}

    def recover_after_crash(self):
        con = connect()
        try:
            stale = rs.mark_stale_sending_ambiguous(con)
            credentials = {c["gmail_user"]: c["refresh_token"] for c in rs.list_credentials(con)}
        finally:
            con.close()
        for row in stale:
            token = credentials.get(row["gmail_user"])
            if token is None:
                continue
            self.logger.append(f"send-relay: stale sending -> ambiguous draft={row['draft_message_id']}", error=True)
            self._notify(self.gmail_factory(token), row["gmail_user"], "(件名不明)", self._account_email(row), rs.AMBIGUOUS)

    def poll_once(self):
        con = connect()
        try:
            credentials = rs.list_credentials(con)
            accounts = [a for a in list_saved_accounts() if a.get("smtp_host")]
            for cred in credentials:
                user = cred["gmail_user"]
                try:
                    gmail = self.gmail_factory(cred["refresh_token"])
                    mine = [a for a in accounts if a.get("destination_email") == user]
                    by_id = {a["id"]: a for a in mine}
                    # 送信済みなのに Gmail への登録が終わっていない行は、ラベルが外れていても片付ける。
                    for row in rs.list_by_state(con, rs.SENT, user):
                        if row["account_id"] in by_id:
                            self._file(con, gmail, row, by_id[row["account_id"]])
                    for account in mine:
                        self._poll_account(con, gmail, user, account)
                except GmailApiError as e:
                    self._label_ids = {k: v for k, v in self._label_ids.items() if k[0] != user}
                    self.logger.append(f"send-relay: gmail error user={user} error={e}", error=True)
                except Exception as e:
                    self.logger.append(f"send-relay: unexpected error user={user} error={e}", error=True)
        finally:
            con.close()

    def _poll_account(self, con, gmail, user: str, account: dict):
        name = label_name(account["email"])
        key = (user, name)
        if key not in self._label_ids:
            self._label_ids[key] = gmail.ensure_label(name)
        label_id = self._label_ids[key]
        for ref in gmail.list_drafts(f'label:"{name}"'):
            if not ref.message_id:
                continue
            row = rs.get_row(con, ref.message_id)
            if row and row["state"] != rs.RETRY:
                continue
            self._send_draft(con, gmail, user, account, label_id, ref)

    def _send_draft(self, con, gmail, user: str, account: dict, label_id: str, ref):
        mid = ref.message_id
        # 取得・確認は claim の前に済ませる。編集途中の版や、消費済みの下書きの別版で行を作らない。
        try:
            draft = gmail.get_draft(ref.draft_id)
        except GmailApiError as e:
            if e.status == 404:  # list と get の間に消えた
                return
            raise
        # drafts.list の q が緩くても別アカウントのラベルの下書きを送らないよう、実際のラベルで確かめる。
        if label_id not in draft.label_ids or draft.message_id != mid:
            return
        # 保存のたびに版 (message id) が変わる。直近に保存された版は編集中かもしれないので、落ち着くまで待つ。
        if self._clock() * 1000 - draft.internal_date < SETTLE_SECONDS * 1000:
            return
        # 下書きは編集しても draft_id が同じ。どれか 1 版でも送信に進んでいたら、他の版は送らない。
        if rs.draft_consumed(con, ref.draft_id):
            return
        if not rs.claim(con, draft_message_id=mid, draft_id=ref.draft_id, gmail_user=user, account_id=account["id"]):
            return
        subject = _subject(draft.raw)
        try:
            outbound = prepare_outbound(draft.raw, account["email"])
        except Exception as e:
            self._fail(con, gmail, mid, user, subject, account, rs.FAILED, str(e))
            return
        try:
            refused = self.smtp_send(account, outbound)
        except Exception as e:
            outcome = classify_send_error(e)
            if outcome == rs.RETRY and rs.get_row(con, mid)["attempts"] >= MAX_ATTEMPTS:
                outcome = rs.FAILED
            self.logger.append(f"send-relay: send {outcome} draft={mid} error={e}", error=True)
            if outcome == rs.RETRY:
                rs.transition(con, mid, rs.SENDING, rs.RETRY, error=str(e))
            else:
                self._fail(con, gmail, mid, user, subject, account, outcome, str(e))
            return
        rs.transition(con, mid, rs.SENDING, rs.SENT, message_id_header=outbound.message_id)
        self.logger.append(f"send-relay: sent draft={mid} account={account['email']}")
        if refused:
            self._notify(gmail, user, subject, account["email"], "partial", detail=", ".join(refused))
        self._file(con, gmail, rs.get_row(con, mid), account, draft=draft)

    def _fail(self, con, gmail, mid, user, subject, account, state, error):
        rs.transition(con, mid, rs.SENDING, state, error=error)
        self._notify(gmail, user, subject, account["email"], state, detail=error)

    def _file(self, con, gmail, row: dict, account: dict, draft: DraftContent | None = None):
        """送信済みコピーを Gmail に入れて下書きを消す。何度失敗しても再送はしない。"""
        mid = row["draft_message_id"]
        try:
            if draft is None:
                try:
                    draft = gmail.get_draft(row["draft_id"])
                except GmailApiError as e:
                    if e.status == 404:  # 下書きが既に無い (ユーザーが消した)
                        if row["gmail_sent_id"]:
                            note = "下書きは既に削除されています (送信済みコピーは作成済み)"
                        else:
                            note = "下書きが見つからず、送信済みコピーは作成していません"
                        rs.transition(con, mid, rs.SENT, rs.FILED, error=note)
                        return
                    raise
                if draft.message_id != mid:
                    # 送信後に編集された。今の下書きは送った内容と違うので、Sent に入れず、消さない。
                    note = "送信後に下書きが編集されたため、送信済みコピーは作成していません (編集後の下書きは残しています)"
                    if row["gmail_sent_id"]:
                        note = "送信済みコピーは作成済みです。送信後に下書きが編集されたため、下書きは残しています"
                    rs.transition(con, mid, rs.SENT, rs.FILED, error=note)
                    return
            if not row["gmail_sent_id"]:
                outbound = prepare_outbound(draft.raw, account["email"], message_id=row["message_id_header"])
                sent_id = gmail.insert_message(outbound.sent_copy_bytes, ["SENT"], draft.thread_id or None)
                rs.update_fields(con, mid, gmail_sent_id=sent_id)
            try:
                gmail.delete_draft(row["draft_id"])
            except GmailApiError as e:
                if e.status != 404:
                    raise
            rs.transition(con, mid, rs.SENT, rs.FILED)
        except Exception as e:
            self.logger.append(f"send-relay: filing will retry draft={mid} error={e}", error=True)

    def _account_email(self, row: dict) -> str:
        for account in list_saved_accounts():
            if account["id"] == row["account_id"]:
                return account["email"]
        return f"account#{row['account_id']}"

    def _notify(self, gmail, user: str, subject: str, account_email: str, kind: str, *, detail: str = ""):
        titles = {
            rs.FAILED: ("送信失敗", "送信されませんでした。下書きを開いて修正・保存すると、もう一度送信されます（ラベルは付けたままで構いません）。"),
            rs.AMBIGUOUS: ("送信結果不明", "相手に届いたか確認してください。この下書きは再送しません。再送が必要な場合は、本文をコピーして新しい下書きを作成してください。"),
            "partial": ("一部の宛先に送れませんでした", "他の宛先には送信済みです。拒否された宛先を確認してください。"),
        }
        title, advice = titles[kind]
        msg = EmailMessage()
        msg["From"] = user
        msg["To"] = user
        msg["Subject"] = f"【社用送信 {title}】{subject}"
        msg.set_content(f"件名: {subject}\nアカウント: {account_email}\n\n{advice}\n\n詳細: {detail}\n")
        try:
            gmail.insert_message(msg.as_bytes(), ["INBOX", "UNREAD"])
        except Exception as e:
            self.logger.append(f"send-relay: notice failed user={user} error={e}", error=True)


def _subject(raw: bytes) -> str:
    try:
        return str(BytesParser(policy=default_policy).parsebytes(raw, headersonly=True)["Subject"] or "(件名なし)")
    except Exception:
        return "(件名なし)"


def run_send_relay(stop: threading.Event, logger: RunLogger, *, relay: SendRelay | None = None):
    """ラベル付きの Gmail 下書きを会社の SMTP で送る。"""
    relay = relay or SendRelay(logger=logger)
    try:
        relay.recover_after_crash()
    except Exception as e:
        logger.append(f"send-relay: startup recovery failed error={e}", error=True)
    while not stop.is_set():
        try:
            relay.poll_once()
        except Exception as e:
            logger.append(f"send-relay: poll failed error={e}", error=True)
        stop.wait(POLL_INTERVAL_SECONDS)
