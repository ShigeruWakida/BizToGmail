from __future__ import annotations

import smtplib
from email.parser import BytesParser
from email.policy import SMTP


SMTP_TIMEOUT_SECONDS = 60


def send_raw_via_smtp(
    *,
    smtp_host: str,
    smtp_port: int,
    use_ssl: bool,
    username: str | None,
    password: str | None,
    destination_email: str,
    raw_bytes: bytes,
):
    parsed = BytesParser(policy=SMTP).parsebytes(raw_bytes)
    envelope_from = username or parsed.get("From") or destination_email

    if use_ssl:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=SMTP_TIMEOUT_SECONDS) as server:
            if username and password:
                server.login(username, password)
            server.sendmail(envelope_from, [destination_email], raw_bytes)
        return

    with smtplib.SMTP(smtp_host, smtp_port, timeout=SMTP_TIMEOUT_SECONDS) as server:
        server.ehlo()
        try:
            server.starttls()
            server.ehlo()
        except smtplib.SMTPNotSupportedError:
            pass
        if username and password:
            server.login(username, password)
        server.sendmail(envelope_from, [destination_email], raw_bytes)


class SmtpPreSendError(Exception):
    """接続・STARTTLS・ログインの失敗。メールは 1 通も送られていない。"""


def send_message_via_smtp(
    *,
    smtp_host: str,
    smtp_port: int,
    use_ssl: bool,
    username: str | None,
    password: str | None,
    envelope_from: str,
    rcpts: list[str],
    raw_bytes: bytes,
) -> dict:
    """明示した送信者・宛先リストで送る。一部宛先が拒否されたときは {宛先: 応答} を返す。

    sendmail 開始前の失敗は SmtpPreSendError、それ以降の失敗は smtplib の例外のまま上げる
    （呼び出し側が「届いていない」と「分からない」を区別するため）。
    """
    try:
        server = smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=SMTP_TIMEOUT_SECONDS) if use_ssl else smtplib.SMTP(smtp_host, smtp_port, timeout=SMTP_TIMEOUT_SECONDS)
        try:
            if not use_ssl:
                server.ehlo()
                try:
                    server.starttls()
                    server.ehlo()
                except smtplib.SMTPNotSupportedError:
                    pass
            if username and password:
                server.login(username, password)
        except BaseException:
            server.close()
            raise
    except (OSError, smtplib.SMTPException) as e:
        raise SmtpPreSendError(str(e)) from e
    with server:
        return server.sendmail(envelope_from, rcpts, raw_bytes)
