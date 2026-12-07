from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.engine import Connection

SENDING = "sending"
SENT = "sent"
FILED = "filed"
FAILED = "failed"
RETRY = "retry"
AMBIGUOUS = "ambiguous"

# 状態機械 (.audit/realtime-relay.md)。送信は高々 1 回なので、sending から後ろへしか戻らない。
# retry -> sending は claim() だけが行う (attempts を増やす)。
ALLOWED_TRANSITIONS: dict[str, frozenset[str]] = {
    SENDING: frozenset({SENT, FAILED, RETRY, AMBIGUOUS}),
    RETRY: frozenset({SENDING}),
    SENT: frozenset({SENT, FILED}),
    FILED: frozenset(),
    FAILED: frozenset(),
    AMBIGUOUS: frozenset(),
}

_UPDATABLE_FIELDS = {"error", "message_id_header", "gmail_sent_id"}


class IllegalTransitionError(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def save_credentials(con: Connection, gmail_user: str, refresh_token: str, scopes: str | None):
    con.execute(
        text(
            """
            INSERT INTO gmail_credentials (gmail_user, refresh_token, scopes, updated_at)
            VALUES (:user, :token, :scopes, :now)
            ON CONFLICT (gmail_user) DO UPDATE SET
                refresh_token = excluded.refresh_token,
                scopes = excluded.scopes,
                updated_at = excluded.updated_at
            """
        ),
        {"user": gmail_user, "token": refresh_token, "scopes": scopes, "now": _now()},
    )
    con.commit()


def get_credentials(con: Connection, gmail_user: str) -> dict | None:
    row = con.execute(
        text("SELECT gmail_user, refresh_token, scopes, updated_at FROM gmail_credentials WHERE gmail_user = :user"),
        {"user": gmail_user},
    ).mappings().first()
    return dict(row) if row else None


def list_credentials(con: Connection) -> list[dict]:
    rows = con.execute(
        text("SELECT gmail_user, refresh_token, scopes, updated_at FROM gmail_credentials ORDER BY gmail_user")
    ).mappings().all()
    return [dict(row) for row in rows]


def claim(con: Connection, *, draft_message_id: str, draft_id: str, gmail_user: str, account_id: int) -> bool:
    """下書きの 1 版を sending にして True を返す。取れなければ False。

    新規行は INSERT ... ON CONFLICT DO NOTHING、retry 行は条件付き UPDATE で取る。
    どちらも 1 文でアトミックなので、2 つの poller が同じ版を両方 sending にすることはない。
    """
    now = _now()
    inserted = con.execute(
        text(
            """
            INSERT INTO outbound_drafts
                (draft_message_id, draft_id, gmail_user, account_id, state, attempts, created_at, updated_at)
            VALUES (:mid, :draft_id, :user, :account_id, 'sending', 1, :now, :now)
            ON CONFLICT (draft_message_id) DO NOTHING
            """
        ),
        {"mid": draft_message_id, "draft_id": draft_id, "user": gmail_user, "account_id": account_id, "now": now},
    ).rowcount
    if inserted:
        con.commit()
        return True
    resumed = con.execute(
        text(
            """
            UPDATE outbound_drafts
            SET state = 'sending', attempts = attempts + 1, updated_at = :now
            WHERE draft_message_id = :mid AND state = 'retry'
            """
        ),
        {"mid": draft_message_id, "now": now},
    ).rowcount
    con.commit()
    return bool(resumed)


def draft_consumed(con: Connection, draft_id: str) -> bool:
    """この draft_id のどの版かが送信に進んだか。進んでいたら別の版も送らない。

    failed (確実に未送信) と retry だけの下書きは送ってよい。
    """
    row = con.execute(
        text(
            "SELECT 1 FROM outbound_drafts WHERE draft_id = :draft_id "
            "AND state IN ('sending', 'sent', 'filed', 'ambiguous') LIMIT 1"
        ),
        {"draft_id": draft_id},
    ).first()
    return row is not None


def transition(con: Connection, draft_message_id: str, from_state: str, to_state: str, **fields):
    if to_state not in ALLOWED_TRANSITIONS.get(from_state, frozenset()):
        raise IllegalTransitionError(f"{from_state} -> {to_state} は許可されていません")
    unknown = set(fields) - _UPDATABLE_FIELDS
    if unknown:
        raise ValueError(f"更新できない列: {sorted(unknown)}")
    assignments = ", ".join(f"{name} = :{name}" for name in fields)
    sql = f"UPDATE outbound_drafts SET state = :to_state, updated_at = :now{', ' + assignments if assignments else ''} " \
          "WHERE draft_message_id = :mid AND state = :from_state"
    updated = con.execute(
        text(sql),
        {"to_state": to_state, "from_state": from_state, "mid": draft_message_id, "now": _now(), **fields},
    ).rowcount
    con.commit()
    if not updated:
        raise IllegalTransitionError(f"{draft_message_id} は {from_state} ではありません")


def update_fields(con: Connection, draft_message_id: str, **fields):
    """状態を変えずに gmail_sent_id などを記録する (sent -> sent)。"""
    transition(con, draft_message_id, SENT, SENT, **fields)


def get_row(con: Connection, draft_message_id: str) -> dict | None:
    row = con.execute(
        text("SELECT * FROM outbound_drafts WHERE draft_message_id = :mid"), {"mid": draft_message_id}
    ).mappings().first()
    return dict(row) if row else None


def list_by_state(con: Connection, state: str, gmail_user: str) -> list[dict]:
    rows = con.execute(
        text("SELECT * FROM outbound_drafts WHERE state = :state AND gmail_user = :user"),
        {"state": state, "user": gmail_user},
    ).mappings().all()
    return [dict(row) for row in rows]


def mark_stale_sending_ambiguous(con: Connection) -> list[dict]:
    """起動時に呼ぶ。sending のまま残った行は送信途中でプロセスが落ちたものなので ambiguous にする。"""
    rows = con.execute(
        text("SELECT * FROM outbound_drafts WHERE state = 'sending'")
    ).mappings().all()
    stale = [dict(row) for row in rows]
    for row in stale:
        transition(
            con, row["draft_message_id"], SENDING, AMBIGUOUS, error="送信中にプロセスが停止しました"
        )
    return stale
