import unittest
from email import policy
from email.parser import BytesParser

from biztogmail_app.outbound import NoRecipientsError, prepare_outbound

DRAFT = (
    "From: =?UTF-8?B?5bGx55Sw5aSq6YOO?= <me@gmail.com>\r\n"
    "To: =?UTF-8?B?55Sw5Lit?= <tanaka@example.co.jp>, b@example.com\r\n"
    "Cc: c@example.com\r\n"
    "Bcc: secret@example.com\r\n"
    "Subject: =?UTF-8?B?44GU5pyJ5L6G?=\r\n"
    "In-Reply-To: <orig@example.com>\r\n"
    "References: <root@example.com> <orig@example.com>\r\n"
    "MIME-Version: 1.0\r\n"
    "Content-Type: text/plain; charset=UTF-8\r\n"
    "Content-Transfer-Encoding: 8bit\r\n"
    "\r\n"
    "本文です\r\n"
).encode("utf-8")


def parse(raw):
    return BytesParser(policy=policy.default).parsebytes(raw)


class PrepareOutboundTests(unittest.TestCase):
    def setUp(self):
        self.out = prepare_outbound(DRAFT, "yamada@tecgihan.co.jp")

    def test_from_address_replaced_and_display_name_kept(self):
        for raw in (self.out.smtp_bytes, self.out.sent_copy_bytes):
            sender = parse(raw)["From"].addresses[0]
            self.assertEqual(sender.addr_spec, "yamada@tecgihan.co.jp")
            self.assertEqual(sender.display_name, "山田太郎")
        self.assertEqual(self.out.envelope_from, "yamada@tecgihan.co.jp")

    def test_recipients_include_bcc(self):
        self.assertEqual(
            set(self.out.rcpts),
            {"tanaka@example.co.jp", "b@example.com", "c@example.com", "secret@example.com"},
        )

    def test_bcc_only_in_sent_copy(self):
        self.assertIsNone(parse(self.out.smtp_bytes)["Bcc"])
        self.assertNotIn(b"secret@example.com", self.out.smtp_bytes)
        self.assertIn("secret@example.com", parse(self.out.sent_copy_bytes)["Bcc"])

    def test_message_id_and_date_added_at_account_domain(self):
        msg = parse(self.out.smtp_bytes)
        self.assertTrue(msg["Message-ID"].endswith("@tecgihan.co.jp>"))
        self.assertEqual(str(msg["Message-ID"]), self.out.message_id)
        self.assertIsNotNone(msg["Date"])

    def test_gmail_message_id_is_replaced_and_can_be_forced(self):
        with_id = b"Message-ID: <abc@mail.gmail.com>\r\n" + DRAFT
        self.assertTrue(prepare_outbound(with_id, "a@tecgihan.co.jp").message_id.endswith("@tecgihan.co.jp>"))
        forced = prepare_outbound(DRAFT, "a@tecgihan.co.jp", message_id="<fixed@tecgihan.co.jp>")
        self.assertEqual(forced.message_id, "<fixed@tecgihan.co.jp>")

    def test_threading_headers_and_body_untouched(self):
        msg = parse(self.out.smtp_bytes)
        self.assertEqual(msg["In-Reply-To"], "<orig@example.com>")
        self.assertEqual(msg["References"], "<root@example.com> <orig@example.com>")
        self.assertEqual(msg["Subject"], parse(DRAFT)["Subject"])
        self.assertIn("本文です", msg.get_content())

    def test_no_recipients_raises(self):
        draft = DRAFT.replace(b"To:", b"X-To:").replace(b"Cc:", b"X-Cc:").replace(b"Bcc:", b"X-Bcc:")
        with self.assertRaises(NoRecipientsError):
            prepare_outbound(draft, "a@tecgihan.co.jp")

    def test_draft_without_from_gets_plain_account_address(self):
        draft = b"To: x@example.com\r\nSubject: s\r\n\r\nbody\r\n"
        sender = parse(prepare_outbound(draft, "a@tecgihan.co.jp").smtp_bytes)["From"].addresses[0]
        self.assertEqual(sender.addr_spec, "a@tecgihan.co.jp")


if __name__ == "__main__":
    unittest.main()
