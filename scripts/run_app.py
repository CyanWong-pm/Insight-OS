#!/usr/bin/env python3
"""Run the project-local Insight OS workbench on loopback only."""
from __future__ import annotations

import argparse
from pathlib import Path
import sys
import threading
import time
import urllib.request
import webbrowser

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))


def main() -> None:
    parser = argparse.ArgumentParser(description="Insight OS 产品研究与公众号工作台")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--schedule-daily", action="store_true", help="启用每日自动联网采集与分析，可能消耗 API 额度")
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error("端口应在 1024–65535 之间")
    from insight_os.app.runtime import prepare_runtime
    prepare_runtime(PROJECT_ROOT)
    import uvicorn
    from insight_os.app.api import create_app

    url = f"http://127.0.0.1:{args.port}"
    if not args.no_browser:
        def open_when_ready() -> None:
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            for _ in range(40):
                try:
                    with opener.open(url + "/api/health", timeout=1) as response:
                        if response.status == 200:
                            webbrowser.open(url)
                            return
                except OSError:
                    time.sleep(0.25)
        threading.Thread(target=open_when_ready, daemon=True).start()
    uvicorn.run(create_app(PROJECT_ROOT, schedule_daily=args.schedule_daily), host="127.0.0.1", port=args.port, access_log=False)


if __name__ == "__main__":
    main()
