from datetime import datetime, timezone
from pathlib import Path

from insight_os.product import browser as browser_module
from insight_os.product.browser import (
    BrowserAgent,
    BrowserWalkthrough,
    WalkStep,
    _auth_text,
    _blocked_scheme,
    _fuzzy_match,
    _registrable_domain,
    _same_site,
    enrich_items_with_walkthrough,
    extract_interactive_elements,
    extract_visible_text,
    filter_nav_elements,
)
from insight_os.product.schema import from_evidence_item
from insight_os.research.lib.schema import Engagement, EvidenceItem, Provenance, utc_now


def _item(website="https://acme.com"):
    return EvidenceItem(
        title="Acme",
        summary="",
        source="producthunt",
        score=0.0,
        engagement=Engagement(score=10),
        provenance=Provenance(
            source="producthunt",
            url="https://www.producthunt.com/posts/acme",
            retrieved_at=utc_now(),
            published_at=datetime.now(timezone.utc),
            external_id="1",
            raw={"website": website, "tagline": "Acme does things"},
        ),
    )


# --- Fake Playwright objects -------------------------------------------------


class FakeLocator:
    def __init__(self, text="", href="", aria="", tag="a", visible=True):
        self._text = text
        self._href = href
        self._aria = aria
        self._tag = tag
        self._visible = visible
        self.clicked = False

    def is_visible(self):
        return self._visible

    def inner_text(self):
        return self._text

    def get_attribute(self, name):
        if name == "aria-label":
            return self._aria
        if name == "href":
            return self._href
        return None

    def evaluate(self, _js):
        return self._tag

    def click(self, timeout=None):
        self.clicked = True


class FakeBody:
    def __init__(self, text):
        self._text = text

    def inner_text(self):
        return self._text


class FakeLocatorSet:
    def __init__(self, elements):
        self._elements = elements

    def all(self):
        return self._elements


class FakePage:
    def __init__(self, title="", url="", elements=None, body_text=""):
        self._title = title
        self.url = url
        self._elements = elements or []
        self._body_text = body_text
        self.screenshots = []
        self.gone_back = 0

    def title(self):
        return self._title

    def locator(self, selector):
        if selector == "body":
            return FakeBody(self._body_text)
        return FakeLocatorSet(self._elements)

    def screenshot(self, path=None):
        self.screenshots.append(path)

    def go_back(self, timeout=None):
        self.gone_back += 1

    def wait_for_timeout(self, ms):
        pass


class ScriptedClient:
    name = "scripted"

    def __init__(self, actions):
        self._actions = list(actions)
        self.calls = 0

    def generate_json(self, model, prompt, **kwargs):
        idx = min(self.calls, len(self._actions) - 1)
        self.calls += 1
        return self._actions[idx]


# --- Pure helpers -----------------------------------------------------------


def test_registrable_domain_strips_www_and_subdomains():
    assert _registrable_domain("https://www.producthunt.com/posts/x") == "producthunt.com"
    assert _registrable_domain("https://app.acme.io/x") == "acme.io"


def test_same_site_allows_relative_and_rejects_foreign():
    assert _same_site("/pricing", "acme.com") is True
    assert _same_site("https://www.acme.com/pricing", "acme.com") is True
    assert _same_site("https://other.com", "acme.com") is False


def test_blocked_scheme():
    assert _blocked_scheme("mailto:a@b.com") is True
    assert _blocked_scheme("tel:+1555") is True
    assert _blocked_scheme("javascript:void(0)") is True
    assert _blocked_scheme("#") is True
    assert _blocked_scheme("https://acme.com") is False


def test_auth_text():
    assert _auth_text("Sign In") is True
    assert _auth_text("sign up now") is True
    assert _auth_text("登录") is True
    assert _auth_text("Pricing") is False


def test_filter_nav_elements_drops_auth_foreign_and_blocked():
    elements = [
        {"text": "Pricing", "href": "/pricing", "tag": "a"},
        {"text": "Sign In", "href": "/login", "tag": "a"},
        {"text": "Docs", "href": "https://docs.other.com", "tag": "a"},
        {"text": "Email us", "href": "mailto:hi@x.com", "tag": "a"},
        {"text": "Changelog", "href": "/changelog", "tag": "a"},
    ]

    result = filter_nav_elements(elements, "acme.com")

    assert [e["text"] for e in result] == ["Pricing", "Changelog"]


def test_fuzzy_match_is_substring_both_ways():
    assert _fuzzy_match("Pricing", "See pricing plans") is True
    assert _fuzzy_match("see pricing plans", "Pricing") is True
    assert _fuzzy_match("Docs", "Pricing") is False


# --- Extraction -------------------------------------------------------------


def test_extract_interactive_elements_visible_dedup_and_labels():
    page = FakePage(
        elements=[
            FakeLocator("Pricing", "/pricing", tag="a"),
            FakeLocator("", "/hidden", aria="Go", tag="button"),
            FakeLocator("", "/empty", aria="", tag="a"),
            FakeLocator("Pricing", "/pricing", tag="a"),  # duplicate
        ]
    )

    elements = extract_interactive_elements(page)

    assert [(e["text"], e["href"]) for e in elements] == [
        ("Pricing", "/pricing"),
        ("Go", "/hidden"),
    ]


def test_extract_visible_text_collapses_whitespace():
    page = FakePage(body_text="  hello   world\n\nfoo  ")

    assert extract_visible_text(page) == "hello world foo"


# --- Decision loop ----------------------------------------------------------


def test_decide_returns_parsed_dict_and_builds_prompt():
    client = ScriptedClient([{"action": "click", "target": "Pricing", "note": "check pricing"}])
    agent = BrowserAgent(client, model="m")

    decision = agent._decide([{"text": "Pricing", "href": "/pricing", "tag": "a"}], "body", "Home", [])

    assert decision["action"] == "click"
    assert decision["target"] == "Pricing"
    assert client.calls == 1


def test_decide_returns_none_on_client_error():
    class Boom:
        name = "boom"

        def generate_json(self, model, prompt, **kwargs):
            raise RuntimeError("boom")

    agent = BrowserAgent(Boom(), model="m")

    assert agent._decide([], "", "", []) is None


# --- Walk loop --------------------------------------------------------------


def test_run_clicks_then_done(tmp_path):
    page = FakePage(
        title="Home",
        url="https://acme.com",
        elements=[FakeLocator("Pricing", "/pricing", tag="a"), FakeLocator("Sign In", "/login", tag="a")],
        body_text="landing",
    )
    client = ScriptedClient([{"action": "click", "target": "Pricing"}, {"action": "done", "target": ""}])
    agent = BrowserAgent(client, model="m", max_steps=4)
    walkthrough = BrowserWalkthrough(product="Acme", url="https://acme.com")

    agent._run(page, "https://acme.com", Path(tmp_path), walkthrough)

    assert walkthrough.status == "ok"
    assert len(walkthrough.steps) == 2
    assert walkthrough.steps[0].clicked_text == "Pricing"
    assert [e["text"] for e in walkthrough.steps[0].elements] == ["Pricing"]  # auth link filtered
    assert walkthrough.summary["landing_title"] == "Home"


def test_run_hard_stops_at_max_steps(tmp_path):
    page = FakePage(
        title="Home",
        url="https://acme.com",
        elements=[FakeLocator("Pricing", "/pricing", tag="a")],
        body_text="landing",
    )
    client = ScriptedClient([{"action": "click", "target": "Pricing"}])
    agent = BrowserAgent(client, model="m", max_steps=3)
    walkthrough = BrowserWalkthrough(product="Acme", url="https://acme.com")

    agent._run(page, "https://acme.com", Path(tmp_path), walkthrough)

    assert len(walkthrough.steps) == 3
    assert walkthrough.status == "ok"


def test_run_without_client_captures_landing_only(tmp_path):
    page = FakePage(
        title="Home",
        url="https://acme.com",
        elements=[FakeLocator("Pricing", "/pricing", tag="a")],
        body_text="hi",
    )
    agent = BrowserAgent(None, model="")
    walkthrough = BrowserWalkthrough(product="Acme", url="https://acme.com")

    agent._run(page, "https://acme.com", Path(tmp_path), walkthrough)

    assert walkthrough.status == "partial"
    assert "no LLM provider" in walkthrough.error
    assert len(walkthrough.steps) == 1


# --- Orchestration ----------------------------------------------------------


def test_enrich_attaches_browser_and_evidence(monkeypatch):
    def fake_walk(self, url, *, root=None, product=""):
        return BrowserWalkthrough(
            product=product or url,
            url=url,
            steps=[WalkStep(step=1, url=url, action="goto", title="Acme", visible_text="The pricing page")],
            summary={
                "landing_title": "Acme",
                "pages": [{"title": "Acme", "url": url, "snippet": "The pricing page"}],
                "screenshots": ["/tmp/x.png"],
            },
        )

    monkeypatch.setattr(browser_module.BrowserAgent, "walk", fake_walk)
    item = _item()

    enrich_items_with_walkthrough([item], client=None, model="")

    assert item.provenance.raw["browser"]["status"] == "ok"
    report = from_evidence_item(item)
    labels = [ref.label for ref in report.evidence]
    assert any(label.startswith("browser:") for label in labels)
    assert report.meta["screenshots"] == ["/tmp/x.png"]


def test_enrich_missing_website_marks_error(monkeypatch):
    item = _item(website="")

    enrich_items_with_walkthrough([item], client=None, model="")

    assert item.provenance.raw["browser"]["status"] == "error"
    assert "missing website" in item.provenance.raw["browser"]["error"]


def test_enrich_swallows_walk_error(monkeypatch):
    def boom(self, url, *, root=None, product=""):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(browser_module.BrowserAgent, "walk", boom)
    item = _item()

    enrich_items_with_walkthrough([item], client=None, model="")

    assert item.provenance.raw["browser"]["status"] == "error"
    assert "RuntimeError" in item.provenance.raw["browser"]["error"]
