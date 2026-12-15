"""User-initiated, temporary browser session for refreshing Douyin login."""

from __future__ import annotations

import json
import os
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from urllib.parse import urlsplit

from insight_os.research.lib.cn.douyin_browser import _COOKIE_PATH, _PAGE_STATE, _read_cookies, douyin_cookies

_LOCK = threading.Lock()
_STATUS = {"status": "idle", "message": "尚未打开抖音登录窗口。"}
_SIGNIN_URL = "https://www.douyin.com/search/%E4%BA%BA%E5%B7%A5%E6%99%BA%E8%83%BD?type=video"
_SESSION_NAMES = {"sessionid", "sessionid_ss"}


def _set_status(status: str, message: str) -> None:
    with _LOCK:
        _STATUS.update(status=status, message=message)


def login_status() -> dict[str, str]:
    with _LOCK:
        return dict(_STATUS)


def start_login() -> dict[str, str]:
    with _LOCK:
        if _STATUS["status"] != "waiting":
            _STATUS.update(status="waiting", message="正在启动本机浏览器，以便登录抖音。")
            try:
                threading.Thread(target=_login, daemon=True, name="douyin-login").start()
            except RuntimeError:
                _STATUS.update(status="failed", message="未能启动抖音登录窗口，请重试。")
        return dict(_STATUS)


def _sessions(cookies: list[dict]) -> set[tuple]:
    now = time.time()
    sessions = set()
    for cookie in douyin_cookies(cookies):
        name, value = cookie.get("name"), cookie.get("value")
        if name not in _SESSION_NAMES or not isinstance(value, str) or not value:
            continue
        try:
            expires = float(cookie.get("expires", -1))
        except (TypeError, ValueError):
            continue
        if expires < 0 or expires > now:
            sessions.add((name, value))
    return sessions


def _save(path: Path, cookies: list[dict]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=path.parent, encoding="utf-8", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(douyin_cookies(cookies), stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def _completed(previous: list[dict], current: list[dict], page_state: str, account_visible: bool) -> bool:
    sessions = _sessions(current)
    return bool(sessions and page_state != "gate" and (sessions - _sessions(previous) or account_visible))


def _failure_kind(exc: Exception) -> str:
    # Playwright exception text can contain full navigated URLs or browser logs.
    for marker in ("ERR_PROXY_CONNECTION_FAILED", "ERR_CONNECTION_TIMED_OUT", "ERR_NAME_NOT_RESOLVED",
                   "ERR_INTERNET_DISCONNECTED", "ERR_CONNECTION_RESET", "ERR_CERT_AUTHORITY_INVALID"):
        if marker in str(exc):
            return marker
    if isinstance(exc, ImportError):
        return "未安装 Playwright"
    return type(exc).__name__


def _open_login_page(page) -> None:
    from playwright.sync_api import Error

    _set_status("waiting", "浏览器窗口已打开，正在连接抖音。")
    try:
        page.goto(_SIGNIN_URL, wait_until="commit", timeout=15000)
    except Error as exc:
        if not page.is_closed():
            _set_status("waiting", f"窗口仍在等待抖音页面加载（{_failure_kind(exc)}）。若出现网络错误，请检查连接并在窗口中刷新。")
        return
    _set_status("waiting", "请在打开的抖音窗口完成登录或验证，完成后保持窗口打开。")


def _wait_for_login(page, context, previous: list[dict], signed_in: Callable[[], bool] = lambda: False) -> tuple[str, str]:
    from playwright.sync_api import Error, TimeoutError

    deadline = time.monotonic() + 180
    consecutive = 0
    while time.monotonic() < deadline:
        if page.is_closed():
            break
        try:
            url = urlsplit(page.url)
            if url.scheme == "https" and url.hostname == "www.douyin.com" and (url.path == "/" or url.path.startswith("/search/")):
                state = page.evaluate(_PAGE_STATE, 1)["state"]
                avatar = page.locator('a[data-e2e="user-info"][href*="/user/"], [data-e2e="user-avatar"] a[href*="/user/"]').first
                current = context.cookies()
                if _completed(previous, current, state, signed_in() or avatar.is_visible()):
                    consecutive += 1
                    if consecutive >= 2:
                        try:
                            _save(_COOKIE_PATH, current)
                        except OSError:
                            return "failed", "无法保存抖音登录状态，请检查本机配置目录的写权限。"
                        return "saved", "抖音登录状态已保存，可以重新搜索。"
                else:
                    consecutive = 0
            else:
                consecutive = 0
            page.wait_for_timeout(750)
        except Error as exc:
            if page.is_closed():
                break
            # During login Douyin can replace the document between url, evaluate
            # and is_visible. Let the new document load within the same deadline.
            if isinstance(exc, TimeoutError) or any(hint in str(exc).lower() for hint in (
                "execution context was destroyed", "because of a navigation", "frame was detached",
                "frame has been detached", "cannot find context with specified id", "navigation interrupted",
            )):
                consecutive = 0
                time.sleep(0.2)
                continue
            return "failed", f"读取抖音登录页面失败（{_failure_kind(exc)}）。请重新打开窗口。"
    if page.is_closed():
        return "closed", "抖音窗口已关闭，原登录信息已保留。"
    return "expired", "等待登录超时。请重新打开抖音登录窗口。"


def _run() -> tuple[str, str]:
    from playwright.sync_api import Error, sync_playwright

    # A damaged saved jar must not prevent the owner from signing in afresh.
    try:
        previous = _read_cookies(_COOKIE_PATH)
    except Exception:
        previous = []
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=False, timeout=10000)
        except Error:
            try:
                browser = playwright.chromium.launch(headless=False, timeout=15000)
            except Error as exc:
                return "failed", f"本机 Chrome 和 Chromium 登录窗口均未能启动（{_failure_kind(exc)}）。请检查浏览器安装和桌面访问。"
        try:
            context = browser.new_context(locale="zh-CN", timezone_id="Asia/Shanghai")
            if previous:
                try:
                    context.add_cookies(previous)
                except Error:
                    previous = []
            verified_account = False

            def observe_self_profile(request):
                nonlocal verified_account
                loc = urlsplit(request.url)
                if (loc.scheme != "https" or loc.hostname != "www.douyin.com"
                        or loc.path.rstrip("/") != "/aweme/v1/web/user/profile/self"):
                    return
                try:
                    response = request.response()
                    if response is not None and response.ok:
                        data = response.json()
                        uid = str((data.get("user") or {}).get("uid") or "")
                        verified_account = data.get("status_code") == 0 and uid.isdigit() and uid != "0"
                except (Error, ValueError, AttributeError):
                    pass

            page = context.new_page()
            page.on("requestfinished", observe_self_profile)
            _open_login_page(page)
            return _wait_for_login(page, context, previous, lambda: verified_account)
        except Error as exc:
            if not browser.is_connected():
                return "closed", "抖音窗口已关闭，原登录信息已保留。"
            return "failed", f"创建或打开抖音登录页面失败（{_failure_kind(exc)}）。请重试。"
        finally:
            with suppress(Error):
                browser.close()


def _login() -> None:
    try:
        outcome = _run()
    except Exception as exc:
        outcome = "failed", f"抖音本机登录会话未能运行（{_failure_kind(exc)}）。请检查 Playwright 和浏览器安装后重试。"
    _set_status(*outcome)
