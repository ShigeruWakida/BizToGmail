from __future__ import annotations

import base64
import time
from dataclasses import dataclass

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import AuthorizedSession
from google.oauth2.credentials import Credentials

from .settings import get_google_client_id, get_google_client_secret

API_ROOT = "https://gmail.googleapis.com/gmail/v1/users/me"
TOKEN_URI = "https://oauth2.googleapis.com/token"
SCOPES = ["https://www.googleapis.com/auth/gmail.modify"]
LABEL_PARENT = "社用送信"


class GmailApiError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class DraftRef:
    draft_id: str
    message_id: str
    thread_id: str


@dataclass(frozen=True)
class DraftContent:
    draft_id: str
    message_id: str
    thread_id: str
    label_ids: tuple[str, ...]
    raw: bytes
    internal_date: int = 0  # ms。最後に保存された時刻


class GmailClient:
    def __init__(self, refresh_token: str, *, session=None):
        if session is None:
            credentials = Credentials(
                None,
                refresh_token=refresh_token,
                token_uri=TOKEN_URI,
                client_id=get_google_client_id(),
                client_secret=get_google_client_secret(),
                scopes=SCOPES,
            )
            session = AuthorizedSession(credentials)
        self._session = session

    def _call(self, method: str, path: str, *, params=None, body=None):
        try:
            response = self._session.request(method, f"{API_ROOT}{path}", params=params, json=body, timeout=30)
        except GoogleAuthError as e:
            raise GmailApiError(f"Gmail 認証に失敗しました: {e}") from e
        except OSError as e:
            raise GmailApiError(f"Gmail への接続に失敗しました: {e}") from e
        if response.status_code >= 400:
            raise GmailApiError(f"{method} {path} -> {response.status_code}: {response.text[:300]}", response.status_code)
        return response.json() if response.content else {}

    def ensure_label(self, name: str) -> str:
        existing = {label["name"]: label["id"] for label in self._call("GET", "/labels").get("labels", [])}
        # 親ラベルが無いと入れ子のラベルが階層表示にならないので先に作る。
        parent, sep, _ = name.partition("/")
        if sep and parent not in existing:
            existing[parent] = self._create_label(parent)
        if name not in existing:
            existing[name] = self._create_label(name)
        return existing[name]

    def _create_label(self, name: str) -> str:
        body = {"name": name, "labelListVisibility": "labelShow", "messageListVisibility": "show"}
        return self._call("POST", "/labels", body=body)["id"]

    def list_drafts(self, query: str) -> list[DraftRef]:
        refs: list[DraftRef] = []
        page_token = None
        while True:
            params = {"q": query, "maxResults": 100}
            if page_token:
                params["pageToken"] = page_token
            data = self._call("GET", "/drafts", params=params)
            for draft in data.get("drafts", []):
                message = draft.get("message", {})
                refs.append(DraftRef(draft["id"], message.get("id", ""), message.get("threadId", "")))
            page_token = data.get("nextPageToken")
            if not page_token:
                return refs

    def get_draft(self, draft_id: str) -> DraftContent:
        data = self._call("GET", f"/drafts/{draft_id}", params={"format": "raw"})
        message = data["message"]
        return DraftContent(
            draft_id=data["id"],
            message_id=message["id"],
            thread_id=message.get("threadId", ""),
            label_ids=tuple(message.get("labelIds", [])),
            raw=_b64decode(message["raw"]),
            internal_date=int(message.get("internalDate") or time.time() * 1000),
        )

    def get_draft_raw(self, draft_id: str) -> bytes:
        return self.get_draft(draft_id).raw

    def insert_message(self, raw: bytes, label_ids: list[str], thread_id: str | None = None) -> str:
        body = {"raw": base64.urlsafe_b64encode(raw).decode("ascii"), "labelIds": label_ids}
        if thread_id:
            body["threadId"] = thread_id
        return self._call("POST", "/messages", body=body)["id"]

    def delete_draft(self, draft_id: str):
        self._call("DELETE", f"/drafts/{draft_id}")


def _b64decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
