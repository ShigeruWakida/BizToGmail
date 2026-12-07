import os
import smtplib
import tempfile
import threading
import unittest
from email import policy
from email.parser import BytesParser
from pathlib import Path

from biztogmail_app import relay_state as rs
from biztogmail_app import state
from biztogmail_app.db import connect, reset_engine
from biztogmail_app.gmail_api import DraftContent, DraftRef, GmailApiError
from biztogmail_app.logging_utils import RunLogger
from biztogmail_app.send_relay import SendRelay, run_send_relay
from biztogmail_app.smtp_client import SmtpPreSendError

USER = "me@gmail.com"
ACCOUNT = "yamada@tecgihan.co.jp"
LABEL = f"社用送信/{ACCOUNT}"


def draft_bytes(subject="見積の件", to="client@example.com"):
    return (
        f"From: Me <{USER}>\r\nTo: {to}\r\nSubject: {subject}\r\n"
        "Content-Type: text/plain; charset=UTF-8\r\n\r\nhello\r\n"
    ).encode("utf-8")


class FakeGmail:
    def __init__(self):
        self.labels = {}
        self.drafts = {}  # draft_id -> dict(message_id, thread_id, label_ids, raw)
        self.inserted = []  # (raw, label_ids, thread_id)
        self.deleted = []
        self.fail_insert_for = 0
        self.get_calls = 0

    def ensure_label(self, name):
        return self.labels.setdefault(name, f"Label_{len(self.labels) + 1}")

    def add_draft(self, draft_id, message_id, labels, raw=None, thread_id="thread-1", internal_date=0):
        self.drafts[draft_id] = {
            "message_id": message_id,
            "thread_id": thread_id,
            "label_names": list(labels),
            "raw": raw or draft_bytes(),
            "internal_date": internal_date,
        }

    def list_drafts(self, query):
        name = query[len('label:"'):-1]
        return [
            DraftRef(d_id, d["message_id"], d["thread_id"])
            for d_id, d in self.drafts.items()
            if name in d["label_names"]
        ]

    def get_draft(self, draft_id):
        self.get_calls += 1
        d = self.drafts.get(draft_id)
        if d is None:
            raise GmailApiError("not found", 404)
        ids = tuple(self.labels[n] for n in d["label_names"] if n in self.labels)
        return DraftContent(draft_id, d["message_id"], d["thread_id"], ids, d["raw"], d["internal_date"])

    def insert_message(self, raw, label_ids, thread_id=None):
        if "SENT" in label_ids and self.fail_insert_for > 0:
            self.fail_insert_for -= 1
            raise GmailApiError("boom", 500)
        self.inserted.append((raw, list(label_ids), thread_id))
        return f"msg-{len(self.inserted)}"

    def delete_draft(self, draft_id):
        self.drafts.pop(draft_id, None)
        self.deleted.append(draft_id)

    def notices(self):
        return [BytesParser(policy=policy.default).parsebytes(r) for r, labels, _ in self.inserted if "INBOX" in labels]

    def sent_copies(self):
        return [(r, t) for r, labels, t in self.inserted if "SENT" in labels]


class FakeSmtp:
    def __init__(self):
        self.calls = []
        self.error = None

    def __call__(self, account, outbound):
        self.calls.append((account["email"], outbound))
        if self.error:
            raise self.error
        return {}


class SendRelayTests(unittest.TestCase):
    def setUp(self):
        reset_engine()
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATABASE_URL"] = f"sqlite:///{Path(self.tmp.name, 'relay.db').as_posix()}"
        self.addCleanup(self.cleanup)
        con = connect()
        rs.save_credentials(con, USER, "refresh", "gmail.modify")
        self.account = state.create_account(
            con, email=ACCOUNT, pop_host="h", source_username=ACCOUNT, pop_password="pw", secret_ref=None,
            source_protocol="imap", source_folder="INBOX", pop_port=993, use_ssl=True,
            destination_email=USER, smtp_host="smtp.example.com", smtp_username=ACCOUNT, smtp_password="pw",
        )
        self.other = state.create_account(
            con, email="other@tecgihan.co.jp", pop_host="h", source_username="o", pop_password="pw", secret_ref=None,
            source_protocol="imap", source_folder="INBOX", pop_port=993, use_ssl=True,
            destination_email="someone-else@gmail.com", smtp_host="smtp.example.com", smtp_password="pw",
        )
        con.close()
        self.gmail = FakeGmail()
        self.smtp = FakeSmtp()
        self.relay = SendRelay(logger=RunLogger(), gmail_factory=lambda token: self.gmail, smtp_send=self.smtp)

    def cleanup(self):
        reset_engine()
        os.environ.pop("DATABASE_URL", None)
        self.tmp.cleanup()

    def row(self, message_id):
        con = connect()
        try:
            return rs.get_row(con, message_id)
        finally:
            con.close()

    def test_labeled_draft_is_sent_once_filed_in_thread_and_deleted(self):
        self.gmail.add_draft("d1", "m1", [LABEL])

        self.relay.poll_once()
        self.relay.poll_once()

        self.assertEqual(len(self.smtp.calls), 1)
        envelope_from = self.smtp.calls[0][1].envelope_from
        self.assertEqual(envelope_from, ACCOUNT)
        copies = self.gmail.sent_copies()
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0][1], "thread-1")
        self.assertEqual(self.gmail.deleted, ["d1"])
        self.assertEqual(self.row("m1")["state"], "filed")
        self.assertEqual(self.gmail.notices(), [])

    def test_unlabeled_draft_is_ignored(self):
        self.gmail.add_draft("d1", "m1", [])
        self.relay.poll_once()
        self.assertEqual(self.smtp.calls, [])

    def test_account_with_other_destination_is_never_used(self):
        self.gmail.add_draft("d1", "m1", ["社用送信/other@tecgihan.co.jp"])
        self.relay.poll_once()
        self.assertEqual(self.smtp.calls, [])
        self.assertNotIn("社用送信/other@tecgihan.co.jp", self.gmail.labels)

    def test_smtp_data_error_fails_and_notifies_without_retry(self):
        self.smtp.error = smtplib.SMTPDataError(554, b"rejected")
        self.gmail.add_draft("d1", "m1", [LABEL], raw=draft_bytes("重要な件"))

        self.relay.poll_once()
        self.relay.poll_once()

        self.assertEqual(len(self.smtp.calls), 1)
        self.assertEqual(self.row("m1")["state"], "failed")
        notices = self.gmail.notices()
        self.assertEqual(len(notices), 1)
        self.assertIn("重要な件", str(notices[0]["Subject"]))
        self.assertIn(ACCOUNT, notices[0].get_content())
        self.assertEqual(self.gmail.sent_copies(), [])

    def test_edited_draft_after_failure_is_sent_as_new_version(self):
        self.smtp.error = smtplib.SMTPRecipientsRefused({"client@example.com": (550, b"no")})
        self.gmail.add_draft("d1", "m1", [LABEL])
        self.relay.poll_once()
        self.assertEqual(self.row("m1")["state"], "failed")

        self.smtp.error = None
        self.gmail.add_draft("d1", "m2", [LABEL])
        self.relay.poll_once()

        self.assertEqual(self.row("m2")["state"], "filed")
        self.assertEqual(len(self.smtp.calls), 2)

    def test_socket_error_mid_send_is_ambiguous_and_never_resent(self):
        self.smtp.error = smtplib.SMTPServerDisconnected("connection lost")
        self.gmail.add_draft("d1", "m1", [LABEL])

        self.relay.poll_once()
        self.smtp.error = None
        self.relay.poll_once()

        self.assertEqual(len(self.smtp.calls), 1)
        self.assertEqual(self.row("m1")["state"], "ambiguous")
        notices = self.gmail.notices()
        self.assertEqual(len(notices), 1)
        self.assertIn("再送しません", notices[0].get_content())

    def test_connect_failure_is_retried_on_next_poll(self):
        self.smtp.error = SmtpPreSendError("connection refused")
        self.gmail.add_draft("d1", "m1", [LABEL])

        self.relay.poll_once()
        self.assertEqual(self.row("m1")["state"], "retry")
        self.smtp.error = None
        self.relay.poll_once()
        self.assertEqual(self.row("m1")["state"], "filed")
        self.assertEqual(len(self.smtp.calls), 2)

    def test_persistent_connect_failure_ends_failed(self):
        self.smtp.error = SmtpPreSendError("login refused")
        self.gmail.add_draft("d1", "m1", [LABEL])
        for _ in range(7):
            self.relay.poll_once()
        self.assertEqual(self.row("m1")["state"], "failed")
        self.assertEqual(len(self.smtp.calls), 5)
        self.assertEqual(len(self.gmail.notices()), 1)

    def test_crash_leaving_sending_becomes_ambiguous_at_startup(self):
        con = connect()
        rs.claim(con, draft_message_id="m1", draft_id="d1", gmail_user=USER, account_id=self.account["id"])
        con.close()
        stop = threading.Event()
        stop.set()

        run_send_relay(stop, RunLogger(), relay=self.relay)

        self.assertEqual(self.row("m1")["state"], "ambiguous")
        self.assertEqual(len(self.gmail.notices()), 1)
        self.assertEqual(self.smtp.calls, [])

    def test_filing_failure_is_retried_without_resending(self):
        self.gmail.fail_insert_for = 1
        self.gmail.add_draft("d1", "m1", [LABEL])

        self.relay.poll_once()
        self.assertEqual(self.row("m1")["state"], "sent")
        self.assertEqual(self.gmail.deleted, [])
        self.relay.poll_once()

        self.assertEqual(self.row("m1")["state"], "filed")
        self.assertEqual(len(self.smtp.calls), 1)
        self.assertEqual(len(self.gmail.sent_copies()), 1)
        self.assertEqual(self.gmail.deleted, ["d1"])

    def test_draft_without_recipients_fails_with_notice(self):
        self.gmail.add_draft("d1", "m1", [LABEL], raw=b"Subject: x\r\n\r\nbody\r\n")
        self.relay.poll_once()
        self.assertEqual(self.row("m1")["state"], "failed")
        self.assertEqual(self.smtp.calls, [])
        self.assertEqual(len(self.gmail.notices()), 1)

    def test_ambiguous_draft_is_never_resent_even_after_edit(self):
        self.smtp.error = smtplib.SMTPServerDisconnected("connection lost")
        self.gmail.add_draft("d1", "m1", [LABEL])
        self.relay.poll_once()
        self.assertEqual(self.row("m1")["state"], "ambiguous")

        self.smtp.error = None
        self.gmail.add_draft("d1", "m2", [LABEL])
        self.relay.poll_once()

        self.assertEqual(len(self.smtp.calls), 1)
        self.assertIsNone(self.row("m2"))
        self.assertIn("新しい下書き", self.gmail.notices()[0].get_content())

    def test_edit_after_successful_send_is_not_sent_again(self):
        self.gmail.fail_insert_for = 1
        self.gmail.add_draft("d1", "m1", [LABEL])
        self.relay.poll_once()
        self.assertEqual(self.row("m1")["state"], "sent")

        self.gmail.add_draft("d1", "m2", [LABEL])
        self.relay.poll_once()

        self.assertEqual(len(self.smtp.calls), 1)
        self.assertIsNone(self.row("m2"))

    def test_edit_while_previous_version_stuck_in_sending_is_not_sent(self):
        con = connect()
        rs.claim(con, draft_message_id="m1", draft_id="d1", gmail_user=USER, account_id=self.account["id"])
        con.close()
        self.gmail.add_draft("d1", "m2", [LABEL])
        self.relay.poll_once()
        self.assertEqual(self.smtp.calls, [])

    def test_refile_after_edit_keeps_edited_draft_and_makes_no_sent_copy(self):
        self.gmail.fail_insert_for = 1
        self.gmail.add_draft("d1", "m1", [LABEL])
        self.relay.poll_once()
        self.gmail.add_draft("d1", "m2", [LABEL], raw=draft_bytes("別の内容"))

        self.relay.poll_once()

        row = self.row("m1")
        self.assertEqual(row["state"], "filed")
        self.assertIn("編集", row["error"])
        self.assertEqual(self.gmail.sent_copies(), [])
        self.assertEqual(self.gmail.deleted, [])
        self.assertIn("d1", self.gmail.drafts)
        self.assertEqual(len(self.smtp.calls), 1)

    def test_refile_with_missing_draft_after_sent_copy_exists_says_so(self):
        con = connect()
        rs.claim(con, draft_message_id="m1", draft_id="d1", gmail_user=USER, account_id=self.account["id"])
        rs.transition(con, "m1", rs.SENDING, rs.SENT)
        rs.update_fields(con, "m1", gmail_sent_id="msg-9")
        con.close()

        self.relay.poll_once()

        row = self.row("m1")
        self.assertEqual(row["state"], "filed")
        self.assertIn("作成済み", row["error"])
        self.assertNotIn("作成していません", row["error"])

    def test_freshly_saved_draft_waits_without_creating_a_row(self):
        now = 1_000_000.0
        relay = SendRelay(logger=RunLogger(), gmail_factory=lambda t: self.gmail, smtp_send=self.smtp, clock=lambda: now)
        self.gmail.add_draft("d1", "m1", [LABEL], internal_date=int((now - 10) * 1000))

        relay.poll_once()
        self.assertIsNone(self.row("m1"))
        self.assertEqual(self.smtp.calls, [])

        now += 60
        relay.poll_once()
        self.assertEqual(self.row("m1")["state"], "filed")
        self.assertEqual(len(self.smtp.calls), 1)

    def test_content_is_fetched_once_per_send(self):
        self.gmail.add_draft("d1", "m1", [LABEL])
        self.relay.poll_once()
        self.assertEqual(self.gmail.get_calls, 1)


class RelayStateTests(unittest.TestCase):
    def setUp(self):
        reset_engine()
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["DATABASE_URL"] = f"sqlite:///{Path(self.tmp.name, 'rs.db').as_posix()}"
        self.con = connect()

    def tearDown(self):
        self.con.close()
        reset_engine()
        os.environ.pop("DATABASE_URL", None)
        self.tmp.cleanup()

    def claim(self):
        return rs.claim(self.con, draft_message_id="m1", draft_id="d1", gmail_user=USER, account_id=1)

    def test_second_claim_of_same_version_is_refused(self):
        self.assertTrue(self.claim())
        self.assertFalse(self.claim())

    def test_illegal_transitions_raise(self):
        self.claim()
        rs.transition(self.con, "m1", rs.SENDING, rs.AMBIGUOUS)
        for target in (rs.SENDING, rs.SENT, rs.RETRY):
            with self.assertRaises(rs.IllegalTransitionError):
                rs.transition(self.con, "m1", rs.AMBIGUOUS, target)

    def test_transition_from_wrong_current_state_raises(self):
        self.claim()
        with self.assertRaises(rs.IllegalTransitionError):
            rs.transition(self.con, "m1", rs.SENT, rs.FILED)

    def test_retry_row_can_be_claimed_again_once(self):
        self.claim()
        rs.transition(self.con, "m1", rs.SENDING, rs.RETRY)
        self.assertTrue(self.claim())
        self.assertFalse(self.claim())
        self.assertEqual(rs.get_row(self.con, "m1")["attempts"], 2)

    def test_draft_consumed_only_by_sending_sent_filed_ambiguous(self):
        self.assertFalse(rs.draft_consumed(self.con, "d1"))
        self.claim()
        self.assertTrue(rs.draft_consumed(self.con, "d1"))
        rs.transition(self.con, "m1", rs.SENDING, rs.RETRY)
        self.assertFalse(rs.draft_consumed(self.con, "d1"))
        self.claim()
        rs.transition(self.con, "m1", rs.SENDING, rs.FAILED)
        self.assertFalse(rs.draft_consumed(self.con, "d1"))
        self.assertFalse(rs.draft_consumed(self.con, "other"))

    def test_credentials_roundtrip(self):
        rs.save_credentials(self.con, USER, "t1", "s")
        rs.save_credentials(self.con, USER, "t2", "s")
        self.assertEqual(rs.get_credentials(self.con, USER)["refresh_token"], "t2")
        self.assertEqual([c["gmail_user"] for c in rs.list_credentials(self.con)], [USER])


if __name__ == "__main__":
    unittest.main()
