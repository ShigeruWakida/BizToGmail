from __future__ import annotations

import os
import signal
import threading
from urllib.request import urlopen

from .imap_idle import run_idle_doorbells
from .logging_utils import RunLogger
from .scheduler import run_due_accounts
from .send_relay import run_send_relay

SWEEP_INTERVAL_SECONDS = 60


def run_sweep(stop: threading.Event, logger: RunLogger):
    """POP アカウントと、IDLE が切れていた間の取りこぼしを拾う定期チェック。"""
    while not stop.is_set():
        try:
            run_due_accounts(logger=logger)
        except Exception as e:
            logger.append(f"sweep failed error={e}", error=True)
        _ping_heartbeat(logger)
        stop.wait(SWEEP_INTERVAL_SECONDS)


def _ping_heartbeat(logger: RunLogger):
    url = os.environ.get("BIZTOGMAIL_HEARTBEAT_URL")
    if not url:
        return
    try:
        with urlopen(url, timeout=10):
            pass
    except Exception as e:
        logger.append(f"heartbeat failed error={e}", error=True)


def run_worker(stop: threading.Event | None = None, logger: RunLogger | None = None):
    stop = stop or threading.Event()
    logger = logger or RunLogger()
    logger.setup("worker")
    roles = {
        "sweep": run_sweep,
        "imap-idle": run_idle_doorbells,
        "send-relay": run_send_relay,
    }
    threads = [
        threading.Thread(target=target, args=(stop, logger), name=name, daemon=True)
        for name, target in roles.items()
    ]
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
    for thread in threads:
        thread.start()
    logger.append("worker started")
    try:
        while not stop.is_set():
            stop.wait(1)
    except KeyboardInterrupt:
        stop.set()
    for thread in threads:
        thread.join(timeout=30)
    logger.append("worker stopped")
