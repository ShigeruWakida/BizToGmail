from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .logging_utils import RunLogger

RECONCILE_INTERVAL_SECONDS = 5 * 60
# worker の停止待ち (30 秒) に収まるよう短めにする。
IDLE_CHECK_TIMEOUT_SECONDS = 10
# RFC 2177: サーバーは 29 分で IDLE を切ることがあるので、その前に張り直す。
IDLE_REISSUE_SECONDS = 25 * 60
BACKOFF_INITIAL_SECONDS = 30
BACKOFF_MAX_SECONDS = 10 * 60


def _default_connect(host: str, port: int, ssl: bool):
    from imapclient import IMAPClient

    return IMAPClient(host, port=port, ssl=ssl, timeout=60)


def _default_run_account_now(account_id: int, logger: RunLogger | None = None):
    from .scheduler import run_account_now

    return run_account_now(account_id, logger=logger)


def _default_list_accounts():
    from .accounts import list_saved_accounts

    return list_saved_accounts()


def _default_resolve_password(account: dict):
    from .secrets import resolve_account_password

    return resolve_account_password(account)


def _default_is_locked_error(exc: BaseException) -> bool:
    from .scheduler import AccountExecutionLockedError

    return isinstance(exc, AccountExecutionLockedError)


@dataclass
class IdleDeps:
    """外部との接点。テストでは偽物に差し替える。"""

    connect: Callable[[str, int, bool], Any] = _default_connect
    run_account_now: Callable[..., Any] = _default_run_account_now
    list_accounts: Callable[[], list] = _default_list_accounts
    resolve_password: Callable[[dict], str | None] = _default_resolve_password
    is_locked_error: Callable[[BaseException], bool] = _default_is_locked_error
    reconcile_interval: float = RECONCILE_INTERVAL_SECONDS
    idle_check_timeout: float = IDLE_CHECK_TIMEOUT_SECONDS
    idle_reissue: float = IDLE_REISSUE_SECONDS
    backoff_initial: float = BACKOFF_INITIAL_SECONDS
    backoff_max: float = BACKOFF_MAX_SECONDS
    join_timeout: float = 40


@dataclass(frozen=True)
class DoorbellConfig:
    account_id: int
    host: str
    port: int
    use_ssl: bool
    username: str
    folder: str
    password: str

    def fingerprint(self) -> tuple:
        # パスワードは平文を持ち回らずハッシュで比較する
        digest = hashlib.sha256(self.password.encode("utf-8")).hexdigest()
        return (self.host, self.port, self.use_ssl, self.username, self.folder, digest)


def _config_for(account: dict, deps: IdleDeps) -> DoorbellConfig | None:
    if not account.get("enabled") or (account.get("source_protocol") or "pop3") != "imap":
        return None
    host = account.get("pop_host") or account.get("smtp_host")
    username = account.get("source_username") or account.get("smtp_username") or account.get("email")
    password = deps.resolve_password(account)
    if not host or not username or not password:
        return None
    use_ssl = account.get("use_ssl")
    if use_ssl is None:
        use_ssl = account.get("smtp_use_ssl", True)
    use_ssl = bool(use_ssl)
    port = account.get("pop_port") or (993 if use_ssl else 143)
    return DoorbellConfig(
        account_id=account["id"],
        host=host,
        port=int(port),
        use_ssl=use_ssl,
        username=username,
        folder=account.get("source_folder") or "INBOX",
        password=password,
    )


class DoorbellThread:
    def __init__(self, config: DoorbellConfig, deps: IdleDeps, logger: RunLogger):
        self.config = config
        self.fingerprint = config.fingerprint()
        self._deps = deps
        self._logger = logger
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._run, name=f"idle-{config.account_id}", daemon=True
        )

    def start(self):
        self._thread.start()

    def request_stop(self):
        self._stop.set()

    def join(self, timeout: float | None = None):
        self._thread.join(timeout)

    def _log(self, message: str, *, error: bool = False):
        self._logger.append(f"imap-idle account_id={self.config.account_id} {message}", error=error)

    def _forward(self):
        try:
            self._deps.run_account_now(self.config.account_id, logger=self._logger)
        except Exception as e:
            if self._deps.is_locked_error(e):
                self._log("sweep is already forwarding; skipped")
            else:
                self._log(f"forward failed error={e}", error=True)

    def _run(self):
        self._backoff = self._deps.backoff_initial
        while not self._stop.is_set():
            client = None
            try:
                client = self._connect()
                self._idle_loop(client)
            except _IdleUnsupported:
                self._safe_close(client)
                self._log("server does not support IDLE; relying on the periodic sweep")
                self._stop.wait()
                return
            except Exception as e:
                self._log(f"connection failed error={e!r}; retry in {self._backoff:.0f}s", error=True)
                self._safe_close(client)
                if self._stop.wait(self._backoff):
                    break
                self._backoff = min(self._backoff * 2, self._deps.backoff_max)
                continue
            self._safe_close(client)

    def _connect(self):
        cfg = self.config
        client = self._deps.connect(cfg.host, cfg.port, cfg.use_ssl)
        try:
            client.login(cfg.username, cfg.password)
            client.select_folder(cfg.folder)
        except BaseException:
            self._safe_close(client)
            raise
        self._log("connected")
        return client

    def _idle_loop(self, client):
        # 切断中に届いた分を拾うため、接続のたびに一度転送を走らせる
        self._forward()
        has_capability = getattr(client, "has_capability", None)
        if has_capability is not None and not has_capability("IDLE"):
            raise _IdleUnsupported()
        while not self._stop.is_set():
            try:
                client.idle()
            except _capability_error() as e:
                raise _IdleUnsupported() from e
            # ログインだけ通って IDLE で落ちる接続が 30 秒ごとに再接続しないよう、ここで初めて backoff を戻す。
            self._backoff = self._deps.backoff_initial
            got_mail = False
            try:
                deadline = time.monotonic() + self._deps.idle_reissue
                while not self._stop.is_set() and time.monotonic() < deadline:
                    responses = client.idle_check(timeout=self._deps.idle_check_timeout)
                    if _has_exists(responses):
                        got_mail = True
                        break
            finally:
                self._finish_idle(client)
            if got_mail and not self._stop.is_set():
                self._forward()

    def _finish_idle(self, client):
        try:
            client.idle_done()
        except Exception as e:
            # 次の idle()/切断処理に任せる。ここで握りつぶすと壊れた接続を使い続けるので再送出する。
            if not self._stop.is_set():
                raise
            self._log(f"idle_done during shutdown error={e!r}")

    def _safe_close(self, client):
        if client is None:
            return
        try:
            client.logout()
        except Exception:
            try:
                client.shutdown()
            except Exception:
                pass


class _IdleUnsupported(Exception):
    pass


def _capability_error():
    from imapclient.exceptions import CapabilityError

    return CapabilityError


def _has_exists(responses) -> bool:
    for response in responses or []:
        if len(response) >= 2 and response[1] == b"EXISTS":
            return True
    return False


def _reconcile(doorbells: dict[int, DoorbellThread], deps: IdleDeps, logger: RunLogger):
    desired: dict[int, DoorbellConfig] = {}
    for account in deps.list_accounts():
        try:
            config = _config_for(account, deps)
        except Exception as e:
            logger.append(f"imap-idle config failed account_id={account.get('id')} error={e}", error=True)
            continue
        if config is not None:
            desired[config.account_id] = config

    for account_id in list(doorbells):
        config = desired.get(account_id)
        if config is None or config.fingerprint() != doorbells[account_id].fingerprint:
            _stop_doorbells([doorbells.pop(account_id)], deps)
            logger.append(f"imap-idle stopped account_id={account_id}")
    for account_id, config in desired.items():
        if account_id not in doorbells:
            doorbell = DoorbellThread(config, deps, logger)
            doorbells[account_id] = doorbell
            doorbell.start()
            logger.append(f"imap-idle started account_id={account_id}")


def _stop_doorbells(doorbells: list[DoorbellThread], deps: IdleDeps):
    for doorbell in doorbells:
        doorbell.request_stop()
    for doorbell in doorbells:
        doorbell.join(deps.join_timeout)


def run_idle_doorbells(stop: threading.Event, logger: RunLogger, deps: IdleDeps | None = None):
    """IMAP アカウントごとに IDLE で待ち、新着で run_account_now を呼ぶ。"""
    deps = deps or IdleDeps()
    doorbells: dict[int, DoorbellThread] = {}
    try:
        while not stop.is_set():
            try:
                _reconcile(doorbells, deps, logger)
            except Exception as e:
                logger.append(f"imap-idle reconcile failed error={e}", error=True)
            stop.wait(deps.reconcile_interval)
    finally:
        _stop_doorbells(list(doorbells.values()), deps)
        doorbells.clear()
