"""Text-driven agentic product walkthrough backed by Playwright.

The idea: open a product's website, extract the *interactive element map*
(buttons/links with visible text, aria-labels, hrefs) plus the visible body
text, and let an existing text-only LLM decide what to click next. Screenshots
are captured at every step and archived for the human reader — they are NOT
sent to the LLM.

This keeps the "simulate clicks to understand a product" goal without needing
a multimodal model: the decision loop reuses the same ``ReasoningClient``
already configured in ``~/.config/insight-os/research/.env`` via
``resolve_runtime``.

Guardrails are hard-coded: same-registrable-domain navigation only, no
login/signup links, no ``mailto:``/``tel:``/``javascript:``, a hard step cap,
and a strict ``click``/``back``/``done`` action set. The browser agent never
fills, types, or submits forms. There is always a safe fallback: with no LLM
provider, or on any error, the landing page is still captured and the walk
degrades rather than raising.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

INTERACTIVE_SELECTOR = "a, button, [role='button'], input[type='submit']"

# Elements whose text or scheme marks them as off-limits.
BLOCKED_SCHEMES = ("mailto:", "tel:", "javascript:", "sms:", "data:")
AUTH_WORDS = (
    "sign in",
    "log in",
    "login",
    "sign up",
    "signup",
    "register",
    "create account",
    "登录",
    "注册",
    "auth",
)

BROWSER_DIR_ENV = "INSIGHT_OS_BROWSER_DIR"
DEFAULT_BROWSER_DIR = Path.cwd() / ".insight" / "browser"

MAX_ELEMENTS = 30
MAX_VISIBLE_TEXT = 2000
MAX_SNIPPET = 200


def browser_root() -> Path:
    """Directory where walkthrough screenshots are written."""
    return Path(os.environ.get(BROWSER_DIR_ENV, DEFAULT_BROWSER_DIR))


@dataclass
class WalkStep:
    """One visited page state plus the action that led to it."""

    step: int
    url: str
    action: str  # "goto" | "click" | "back"
    title: str = ""
    clicked_text: str = ""
    visible_text: str = ""
    screenshot_path: str = ""
    note: str = ""
    elements: list[dict[str, str]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "step": self.step,
            "url": self.url,
            "action": self.action,
            "title": self.title,
            "clicked_text": self.clicked_text,
            "visible_text": self.visible_text,
            "screenshot_path": self.screenshot_path,
            "note": self.note,
            "elements": self.elements,
        }


@dataclass
class BrowserWalkthrough:
    """The complete walk of one product website."""

    product: str
    url: str
    steps: list[WalkStep] = field(default_factory=list)
    status: str = "ok"  # "ok" | "partial" | "error"
    error: str | None = None
    summary: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "product": self.product,
            "url": self.url,
            "status": self.status,
            "error": self.error,
            "steps": [step.to_dict() for step in self.steps],
            "summary": self.summary,
        }


# ---------------------------------------------------------------------------
# Pure extraction helpers (operate on a duck-typed Playwright Page/Locator so
# they are unit-testable without a browser).
# ---------------------------------------------------------------------------


def extract_interactive_elements(page: Any) -> list[dict[str, str]]:
    """Return visible, deduped interactive elements as ``{text, href, tag}``."""
    out: list[dict[str, str]] = []
    try:
        locators = page.locator(INTERACTIVE_SELECTOR).all()
    except Exception:
        return out
    seen: set[tuple[str, str]] = set()
    for loc in locators:
        try:
            if not loc.is_visible():
                continue
            text = (loc.inner_text() or "").strip()
            aria = (loc.get_attribute("aria-label") or "").strip()
            href = (loc.get_attribute("href") or "").strip()
            tag = ""
            try:
                tag = (loc.evaluate("el => el.tagName") or "").lower()
            except Exception:
                pass
            label = text or aria
            if not label:
                continue
            key = (label.lower(), href)
            if key in seen:
                continue
            seen.add(key)
            out.append({"text": label, "href": href, "tag": tag})
        except Exception:
            continue
    return out[:MAX_ELEMENTS]


def extract_visible_text(page: Any) -> str:
    """Return the visible body text, whitespace-collapsed and truncated."""
    try:
        text = page.locator("body").inner_text() or ""
    except Exception:
        return ""
    return _truncate(text, MAX_VISIBLE_TEXT)


def filter_nav_elements(elements: list[dict[str, str]], start_host: str) -> list[dict[str, str]]:
    """Drop off-limits and off-site elements, keeping a safe in-site nav set."""
    result: list[dict[str, str]] = []
    for element in elements:
        href = element.get("href") or ""
        text = (element.get("text") or "").lower()
        if _blocked_scheme(href):
            continue
        if _auth_text(text):
            continue
        if href and not _same_site(href, start_host):
            continue
        result.append(element)
    return result


def _same_site(href: str, start_host: str) -> bool:
    """True for relative paths or absolute URLs on the same registrable domain."""
    if not href or href.startswith(("#", "/")):
        return True
    if not href.lower().startswith(("http://", "https://")):
        return True  # scheme-relative or bare path
    return _registrable_domain(href) == start_host


def _registrable_domain(url: str) -> str:
    """Naive registrable-domain approximation (last two labels, minus www).

    Good enough for guardrails on consumer product sites; does not handle
    multi-part public suffixes like ``co.uk``.
    """
    host = (urlparse(url).hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    parts = host.split(".")
    return ".".join(parts[-2:]) if len(parts) > 2 else host


def _blocked_scheme(href: str) -> bool:
    lowered = href.lower()
    return lowered.startswith(BLOCKED_SCHEMES) or lowered == "#"


def _auth_text(text: str) -> bool:
    lowered = (text or "").lower()
    return any(word in lowered for word in AUTH_WORDS)


def _fuzzy_match(target: str, text: str) -> bool:
    t = (target or "").lower().strip()
    s = (text or "").lower().strip()
    if not t or not s:
        return False
    return t in s or s in t


def _truncate(value: Any, limit: int) -> str:
    value = " ".join(str(value or "").split())
    if len(value) <= limit:
        return value
    return value[: max(limit - 3, 0)].rstrip() + "..."


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9一-鿿]+", "-", value or "").strip("-")
    return slug[:40] or ""


# ---------------------------------------------------------------------------
# Agent
# ---------------------------------------------------------------------------


class BrowserAgent:
    """Drives a product-site walk using a text-only reasoning client."""

    def __init__(
        self,
        client: Any,
        model: str = "",
        *,
        max_steps: int = 6,
        timeout_ms: int = 15000,
        headless: bool = True,
    ) -> None:
        self.client = client
        self.model = model
        self.max_steps = max_steps
        self.timeout_ms = timeout_ms
        self.headless = headless

    def walk(self, url: str, *, root: str | Path | None = None, product: str = "") -> BrowserWalkthrough:
        root_path = Path(root) if root is not None else browser_root()
        root_path.mkdir(parents=True, exist_ok=True)
        walkthrough = BrowserWalkthrough(product=product or url, url=url)
        if not url:
            walkthrough.status = "error"
            walkthrough.error = "missing website url"
            return walkthrough
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            walkthrough.status = "error"
            walkthrough.error = "playwright not installed (pip install -e '.[browser]' && playwright install chromium)"
            return walkthrough
        try:
            with sync_playwright() as p:
                browser = p.chromium.launch(headless=self.headless)
                try:
                    context = browser.new_context(viewport={"width": 1280, "height": 900})
                    page = context.new_page()
                    page.goto(url, timeout=self.timeout_ms, wait_until="domcontentloaded")
                    try:
                        page.wait_for_timeout(1500)
                    except Exception:
                        pass
                    self._run(page, url, root_path, walkthrough)
                finally:
                    browser.close()
        except Exception as exc:
            walkthrough.status = "error"
            walkthrough.error = f"{type(exc).__name__}: {exc}"
        return walkthrough

    def _run(self, page: Any, start_url: str, root_path: Path, walkthrough: BrowserWalkthrough) -> None:
        start_host = _registrable_domain(start_url)
        last_action = "goto"
        step_no = 0
        while step_no < self.max_steps:
            step_no += 1
            url = _safe_url(page)
            title = _safe_title(page)
            elements = filter_nav_elements(extract_interactive_elements(page), start_host)
            visible_text = extract_visible_text(page)
            screenshot = _screenshot(page, root_path, step_no, title or url)
            walkthrough.steps.append(
                WalkStep(
                    step=step_no,
                    url=url,
                    action=last_action,
                    title=title,
                    visible_text=visible_text,
                    screenshot_path=screenshot,
                    elements=elements,
                )
            )

            if self.client is None:
                walkthrough.status = "partial"
                walkthrough.error = "no LLM provider configured; captured landing page only"
                break

            decision = self._decide(elements, visible_text, title, walkthrough.steps)
            if decision is None:
                walkthrough.status = "partial"
                walkthrough.error = walkthrough.error or "LLM returned no decision"
                break

            action = (decision.get("action") or "").lower()
            if action == "done":
                break  # status stays "ok"
            if action == "back":
                last_action = "back"
                try:
                    page.go_back(timeout=self.timeout_ms)
                except Exception:
                    walkthrough.status = "partial"
                    walkthrough.error = walkthrough.error or "go_back failed"
                    break
                continue

            target = str(decision.get("target") or "").strip()
            if action != "click" or not target:
                walkthrough.status = "partial"
                walkthrough.error = walkthrough.error or f"unrecognized action {action!r}"
                break

            clicked = self._click(page, target)
            if not clicked:
                walkthrough.status = "partial"
                walkthrough.error = walkthrough.error or f"no element matched target {target!r}"
                break
            walkthrough.steps[-1].clicked_text = clicked
            last_action = "click"
            try:
                page.wait_for_timeout(1200)
            except Exception:
                pass

        walkthrough.summary = _summarize(walkthrough.steps)

    def _decide(
        self,
        elements: list[dict[str, str]],
        visible_text: str,
        title: str,
        steps: list[WalkStep],
    ) -> dict[str, Any] | None:
        prompt = _state_prompt(elements, visible_text, title, steps)
        try:
            data = self.client.generate_json(self.model, prompt)
        except Exception:
            return None
        return data if isinstance(data, dict) else None

    def _click(self, page: Any, target: str) -> str:
        try:
            locators = page.locator(INTERACTIVE_SELECTOR).all()
        except Exception:
            return ""
        for loc in locators:
            try:
                if not loc.is_visible():
                    continue
                text = (loc.inner_text() or "").strip()
                aria = (loc.get_attribute("aria-label") or "").strip()
                if _fuzzy_match(target, text) or _fuzzy_match(target, aria):
                    loc.click(timeout=self.timeout_ms)
                    return text or aria
            except Exception:
                continue
        return ""


def _safe_title(page: Any) -> str:
    try:
        return (page.title() or "").strip()
    except Exception:
        return ""


def _safe_url(page: Any) -> str:
    try:
        return page.url or ""
    except Exception:
        return ""


def _screenshot(page: Any, root: Path, step_no: int, label: str) -> str:
    slug = _slugify(label) or f"step-{step_no}"
    path = root / f"{step_no:02d}_{slug}.png"
    try:
        page.screenshot(path=str(path))
        return str(path)
    except Exception:
        return ""


def _state_prompt(
    elements: list[dict[str, str]],
    visible_text: str,
    title: str,
    steps: list[WalkStep],
) -> str:
    element_lines = "\n".join(
        f"- {element['text']}" + (f"  [{element['href']}]" if element.get("href") else "")
        for element in elements
    ) or "(no links found)"
    history = ""
    if len(steps) > 1:
        history = "已访问: " + " → ".join(step.title or step.url for step in steps[:-1]) + "\n"
    return f"""你是资深产品分析师,正在自动逛一个产品的官网,目标是理解它「做什么、怎么用、如何收费、上手难不难」。

当前页面标题: {title}
{history}
【页面正文(截断)】
{visible_text}

【可点元素】
{element_lines}

决定下一步,输出严格 JSON(字段: action, target, note):
- action: "click" 点一个值得深入的元素; "back" 返回上一页(仅当当前页没价值); "done" 已收集够信息。
- target: 当 action="click" 时,必须精确等于【可点元素】里某一条的文字(或它的子串);其他动作填空串。
- note: 一句话中文说明为什么。

约束: 只点站内链接;不点登录/注册;不要重复点已访问过的页面。"""


def _summarize(steps: list[WalkStep]) -> dict[str, Any]:
    pages: list[dict[str, Any]] = []
    screenshots: list[str] = []
    for step in steps:
        if step.screenshot_path:
            screenshots.append(step.screenshot_path)
        pages.append({"title": step.title, "url": step.url, "snippet": _truncate(step.visible_text, MAX_SNIPPET)})
    return {
        "landing_title": steps[0].title if steps else "",
        "pages": pages,
        "screenshots": screenshots,
    }


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------


def enrich_items_with_walkthrough(
    items: list[Any],
    *,
    client: Any = None,
    model: str = "",
    max_steps: int = 6,
    headless: bool = True,
    root: str | Path | None = None,
) -> None:
    """Run a browser walkthrough for each item and attach it to ``raw["browser"]``.

    Reads the product website from ``item.provenance.raw["website"]`` (set by the
    ProductHunt source). Each item's failures are recorded per-item and never
    raise, mirroring ``snapshot.attach_snapshot``.
    """
    agent = BrowserAgent(client, model, max_steps=max_steps, headless=headless)
    for item in items:
        website = str(((item.provenance.raw or {}).get("website") or "")).strip()
        if not website:
            walkthrough = BrowserWalkthrough(product=item.title, url="", status="error", error="missing website url")
        else:
            try:
                walkthrough = agent.walk(website, root=root, product=item.title)
            except Exception as exc:
                walkthrough = BrowserWalkthrough(
                    product=item.title,
                    url=website,
                    status="error",
                    error=f"{type(exc).__name__}: {exc}",
                )
        item.provenance.raw = dict(item.provenance.raw or {})
        item.provenance.raw["browser"] = walkthrough.to_dict()
