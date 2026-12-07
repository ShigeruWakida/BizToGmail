from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .settings import LOG_DIR


@dataclass
class RunLogger:
    log_file_path: Path | None = None

    def setup(self, command_name: str):
        if _log_to_stdout():
            self.log_file_path = None
            return
        LOG_DIR.mkdir(exist_ok=True)
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.log_file_path = LOG_DIR / f"{command_name}-{timestamp}.log"

    def append(self, message: str, *, error: bool = False):
        level = "ERROR" if error else "INFO"
        if _log_to_stdout():
            # 常時起動の worker は実行ごとにファイルを作ると溜まり続けるので journald に任せる。
            print(f"[{level}] {message}", flush=True)
            return
        if self.log_file_path is None:
            return
        timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        with self.log_file_path.open("a", encoding="utf-8") as f:
            f.write(f"{timestamp} [{level}] {message}\n")


def _log_to_stdout() -> bool:
    return os.environ.get("BIZTOGMAIL_LOG_STDOUT") == "1"
