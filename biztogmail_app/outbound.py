from __future__ import annotations

from dataclasses import dataclass
from email import policy
from email.headerregistry import Address
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import formatdate, make_msgid


class NoRecipientsError(ValueError):
    """To / Cc / Bcc のどこにも宛先がない下書き。"""


@dataclass(frozen=True)
class Outbound:
    envelope_from: str
    rcpts: tuple[str, ...]
    smtp_bytes: bytes
    sent_copy_bytes: bytes
    message_id: str


def prepare_outbound(raw_draft: bytes, account_email: str, *, message_id: str | None = None) -> Outbound:
    """Gmail の下書き(raw)を、会社アドレスから送るための 2 通りのバイト列に変換する。

    smtp_bytes は Bcc を除いた配送用、sent_copy_bytes は Bcc を残した Gmail「送信済み」用。
    message_id を渡すと、送信済みの再ファイリング時に同じ Message-ID を再現できる。
    """
    msg = BytesParser(policy=policy.SMTP).parsebytes(raw_draft)

    rcpts = _collect_recipients(msg)
    if not rcpts:
        raise NoRecipientsError("宛先 (To/Cc/Bcc) がありません")

    _rewrite_from(msg, account_email)

    if message_id:
        _replace(msg, "Message-ID", message_id)
    elif not msg["Message-ID"]:
        msg["Message-ID"] = make_msgid(domain=account_email.rpartition("@")[2])
    if not msg["Date"]:
        msg["Date"] = formatdate(localtime=True)

    sent_copy = msg.as_bytes(policy=policy.SMTP)
    del msg["Bcc"]
    smtp_bytes = msg.as_bytes(policy=policy.SMTP)
    return Outbound(
        envelope_from=account_email,
        rcpts=tuple(rcpts),
        smtp_bytes=smtp_bytes,
        sent_copy_bytes=sent_copy,
        message_id=str(msg["Message-ID"]).strip(),
    )


def _collect_recipients(msg: EmailMessage) -> list[str]:
    seen: dict[str, str] = {}
    for name in ("To", "Cc", "Bcc"):
        for header in msg.get_all(name, []):
            for address in header.addresses:
                if address.addr_spec:
                    seen.setdefault(address.addr_spec.lower(), address.addr_spec)
    return list(seen.values())


def _rewrite_from(msg: EmailMessage, account_email: str):
    username, _, domain = account_email.rpartition("@")
    display_name = ""
    header = msg["From"]
    if header is not None and header.addresses:
        display_name = header.addresses[0].display_name
    _replace(msg, "From", Address(display_name=display_name, username=username, domain=domain))


def _replace(msg: EmailMessage, name: str, value):
    del msg[name]
    msg[name] = value
