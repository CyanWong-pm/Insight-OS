from __future__ import annotations

import os
import sys


DEBUG = os.environ.get("LAST30DAYS_DEBUG", "").lower() in {"1", "true", "yes"}


def debug(msg: str) -> None:
    if DEBUG:
        sys.stderr.write(f"[DEBUG] {msg}\n")
        sys.stderr.flush()


def source_log(prefix: str, msg: str, *, tty_only: bool = True) -> None:
    if tty_only and not sys.stderr.isatty():
        return
    sys.stderr.write(f"[{prefix}] {msg}\n")
    sys.stderr.flush()
