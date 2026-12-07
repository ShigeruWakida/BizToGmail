from __future__ import annotations

import threading

from .logging_utils import RunLogger


def run_idle_doorbells(stop: threading.Event, logger: RunLogger):
    """IMAP アカウントごとに IDLE で待ち、新着で run_account_now を呼ぶ。（未実装）"""
    logger.append("imap-idle: not implemented yet")
