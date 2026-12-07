import smtplib
import socket
import unittest
from unittest.mock import MagicMock, patch

from biztogmail_app.send_relay import classify_send_error
from biztogmail_app import relay_state as rs
from biztogmail_app.smtp_client import SmtpPreSendError, send_message_via_smtp, send_raw_via_smtp

ARGS = dict(
    smtp_host="h", smtp_port=25, use_ssl=False, username="u", password="p",
    envelope_from="a@b.c", rcpts=["x@y.z"], raw_bytes=b"Subject: s\r\n\r\nb\r\n",
)


class SmtpTimeoutTests(unittest.TestCase):
    def test_every_connection_gets_a_timeout(self):
        for use_ssl, cls in ((False, "SMTP"), (True, "SMTP_SSL")):
            with patch(f"smtplib.{cls}") as smtp:
                send_message_via_smtp(**{**ARGS, "use_ssl": use_ssl})
            self.assertEqual(smtp.call_args.kwargs["timeout"], 60)
        for use_ssl, cls in ((False, "SMTP"), (True, "SMTP_SSL")):
            with patch(f"smtplib.{cls}") as smtp:
                send_raw_via_smtp(
                    smtp_host="h", smtp_port=25, use_ssl=use_ssl, username="u", password="p",
                    destination_email="x@y.z", raw_bytes=ARGS["raw_bytes"],
                )
            self.assertEqual(smtp.call_args.kwargs["timeout"], 60)

    def test_timeout_while_sending_is_ambiguous(self):
        with patch("smtplib.SMTP") as smtp:
            server = smtp.return_value
            server.__enter__.return_value = server
            server.sendmail.side_effect = socket.timeout("timed out")
            with self.assertRaises(Exception) as ctx:
                send_message_via_smtp(**ARGS)
        self.assertEqual(classify_send_error(ctx.exception), rs.AMBIGUOUS)

    def test_timeout_during_connect_or_login_is_retry(self):
        with patch("smtplib.SMTP", side_effect=socket.timeout("timed out")):
            with self.assertRaises(SmtpPreSendError) as ctx:
                send_message_via_smtp(**ARGS)
        self.assertEqual(classify_send_error(ctx.exception), rs.RETRY)

        with patch("smtplib.SMTP") as smtp:
            smtp.return_value.login.side_effect = socket.timeout("timed out")
            with self.assertRaises(SmtpPreSendError):
                send_message_via_smtp(**ARGS)


if __name__ == "__main__":
    unittest.main()
