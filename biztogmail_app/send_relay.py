from __future__ import annotations

import threading

from .logging_utils import RunLogger


def run_send_relay(stop: threading.Event, logger: RunLogger):
    """ラベル付きの Gmail 下書きを会社の SMTP で送る。（未実装）"""
    logger.append("send-relay: not implemented yet")
