"""Safe L0 public-page capture for evidence-linked report visuals."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse


@dataclass
class PageCapture:
    url: str
    title: str
    screenshot_path: str
    visible_text: str
    width: int
    height: int
    status_code: int | None = None
    focus_text: str | None = None
    focus_found: bool = False

    def to_dict(self) -> dict[str, object]:
        return {
            "url": self.url,
            "title": self.title,
            "screenshot_path": self.screenshot_path,
            "visible_text": self.visible_text,
            "width": self.width,
            "height": self.height,
            "status_code": self.status_code,
            "focus_text": self.focus_text,
            "focus_found": self.focus_found,
        }


def capture_public_page(
    url: str,
    destination: str | Path,
    *,
    width: int = 1440,
    height: int = 1000,
    full_page: bool = False,
    focus_text: str | None = None,
    timeout_ms: int = 30000,
) -> PageCapture:
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("capture URL must be an absolute http(s) URL")
    if width < 320 or height < 320:
        raise ValueError("capture viewport is too small")

    destination_path = Path(destination)
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError("Playwright is required: pip install -e '.[browser]'") from exc

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            context = browser.new_context(
                viewport={"width": width, "height": height},
                color_scheme="light",
                locale="en-US",
                reduced_motion="reduce",
            )
            page = context.new_page()
            response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
            try:
                page.wait_for_load_state("networkidle", timeout=min(timeout_ms, 8000))
            except Exception:
                pass
            _dismiss_common_consent(page)
            title = (page.title() or parsed.netloc).strip()
            visible_text = _visible_text(page)
            status_code = response.status if response is not None else None
            if status_code is not None and status_code >= 400:
                raise RuntimeError(f"capture target returned HTTP {status_code}: {url}")
            if re.match(r"^404(?:\s|$)", visible_text, re.I):
                raise RuntimeError(f"capture target rendered a 404 page: {url}")
            focus_found = False
            if focus_text:
                try:
                    headings = page.get_by_role("heading", name=focus_text, exact=False)
                    target = headings.first if headings.count() else page.get_by_text(focus_text, exact=False).first
                    if target.count() and target.is_visible():
                        target.scroll_into_view_if_needed(timeout=3000)
                        page.evaluate("window.scrollBy(0, -120)")
                        page.wait_for_timeout(250)
                        focus_found = True
                except Exception:
                    focus_found = False
            page.screenshot(path=str(destination_path), full_page=full_page, animations="disabled")
        finally:
            browser.close()
    return PageCapture(
        url=url,
        title=title,
        screenshot_path=str(destination_path.resolve()),
        visible_text=visible_text,
        width=width,
        height=height,
        status_code=status_code,
        focus_text=focus_text,
        focus_found=focus_found,
    )


def _dismiss_common_consent(page) -> None:
    labels = [
        re.compile(r"^(accept|accept all|allow all|agree|got it)$", re.I),
        re.compile(r"^(接受|全部接受|同意|我知道了)$"),
    ]
    for label in labels:
        try:
            locator = page.get_by_role("button", name=label)
            if locator.count():
                locator.first.click(timeout=1200)
                return
        except Exception:
            continue


def _visible_text(page, limit: int = 1800) -> str:
    try:
        text = page.locator("body").inner_text(timeout=3000)
    except Exception:
        return ""
    compact = " ".join((text or "").split())
    return compact[:limit]
