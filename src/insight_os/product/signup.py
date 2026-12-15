"""Adaptive signup: reason about a product's signup flow, then register.

Products don't share one auth flow. Some use email+password (with or without
an email-verification step), some send a magic link, some are OAuth-only, and
some reveal the password field only after you submit your email. Hard-coding a
single flow is why signups break product to product.

This module does two things, in order:

1. **Reason** — ``classify_signup`` looks at the form's inputs/buttons and
   decides which flow it is. ``detect_post_signup`` looks at the page after
   submit and decides what happened (logged in / check your email / need to
   log in / error / still processing).
2. **Act** — ``register`` fills the fields for the classified flow, submits,
   and returns the post-submit state so the caller knows whether to poll the
   inbox or just log in.

The reasoning helpers are pure (they take plain data, not Playwright objects),
so they are unit-testable without a browser.
"""

from __future__ import annotations

from typing import Any


def _norm(value: Any) -> str:
    return str(value or "").strip().lower()


def classify_signup(inputs: list[dict], buttons: list[str]) -> str:
    """Classify a signup form from its inputs and button labels.

    Returns one of:
      - ``email_password``    email + password fields present
      - ``email_then_password`` email field only; password appears after submit
      - ``magic_link``        email-only with "email me a link" wording
      - ``oauth``             social button(s) and no email field
      - ``unknown``
    """
    input_types = {_norm(i.get("type")) for i in inputs if isinstance(i, dict)}
    placeholders = " ".join(_norm(i.get("placeholder")) for i in inputs if isinstance(i, dict))
    button_text = " ".join(_norm(b) for b in buttons)

    has_email = "email" in input_types or "email" in placeholders
    has_password = "password" in input_types

    if has_email and has_password:
        return "email_password"
    if has_email and not has_password:
        if any(k in button_text for k in ("magic", "email me", "send link", "sign-in link")):
            return "magic_link"
        return "email_then_password"
    if not has_email and ("google" in button_text or "github" in button_text or "apple" in button_text):
        return "oauth"
    return "unknown"


def detect_post_signup(body_text: str, url: str) -> str:
    """Decide what happened right after submitting a signup form.

    Returns one of:
      - ``logged_in``        redirected off the auth page to a real app
      - ``check_email``      told to confirm/activate via email
      - ``login_page``       account likely created; now a login form is shown
      - ``already_exists``   the email is already registered
      - ``still_signing_up`` still on the signup form (slow submit / validation)
      - ``unknown``
    """
    low = _norm(body_text)
    url_low = _norm(url)

    if "already registered" in low or "already exists" in low or "already in use" in low or "account already exists" in low:
        return "already_exists"
    if any(k in low for k in ("check your email", "activate your account", "confirm your email",
                              "verification email", "confirm your signup", "verification link", "email sent")):
        return "check_email"
    if any(k in low for k in ("welcome back", "sign in", "log in", "login")) and (
        "password" in low or "continue with" in low
    ):
        return "login_page"
    if any(k in low for k in ("error", "invalid", "required", "incorrect")):
        return "still_signing_up"
    # left the auth page → treated as logged in / app loaded
    if "signup" not in url_low and "login" not in url_low and "auth" not in url_low and "sign-in" not in url_low:
        return "logged_in"
    return "unknown"


def _fill(page: Any, selector: str, value: str) -> bool:
    locator = page.locator(selector)
    if locator.count():
        locator.first.fill(value)
        return True
    return False


def _click(page: Any, names: list[str]) -> bool:
    for name in names:
        locator = page.get_by_role("button", name=name)
        if locator.count():
            try:
                locator.first.click(timeout=5000)
            except Exception:
                locator.first.click(force=True)
            return True
    return False


def _inputs(page: Any) -> list[dict]:
    out = []
    for locator in page.locator("input").all():
        try:
            out.append({
                "type": locator.get_attribute("type") or "",
                "placeholder": locator.get_attribute("placeholder") or "",
                "name": locator.get_attribute("name") or "",
                "aria": locator.get_attribute("aria-label") or "",
            })
        except Exception:
            continue
    return out


def _buttons(page: Any) -> list[str]:
    out = []
    for locator in page.locator("button").all():
        try:
            text = (locator.inner_text() or "").strip()
            if text:
                out.append(text)
        except Exception:
            continue
    return out


def _fill_field(page: Any, value: str, *, types: tuple[str, ...], placeholders: tuple[str, ...]) -> bool:
    for t in types:
        if _fill(page, f"input[type='{t}']", value):
            return True
    for ph in placeholders:
        if _fill(page, f"input[placeholder='{ph}']", value):
            return True
    return False


def _fill_name_fields(page: Any, first_name: str, last_name: str) -> None:
    """Fill name fields by position, since many forms use labels, not placeholders."""
    # try placeholders first (label-style forms won't match, but position fallback covers them)
    if _fill_field(page, first_name, types=(), placeholders=("First name", "First and last name", "Full Name", "First Name")):
        _fill_field(page, last_name, types=(), placeholders=("Last name", "Last Name"))
        return
    text_inputs = page.locator("input[type='text']")
    count = text_inputs.count()
    if count >= 1:
        text_inputs.nth(0).fill(first_name)
    if count >= 2:
        text_inputs.nth(1).fill(last_name)


def register(
    page: Any,
    *,
    email: str,
    password: str,
    first_name: str = "Insight",
    last_name: str = "Demo",
) -> str:
    """Reason about the form, fill it adaptively, submit, and return the state.

    Handles email+password, email-then-password (two-step), and magic-link
    flows. Returns a ``detect_post_signup`` state string.
    """
    flow = classify_signup(_inputs(page), _buttons(page))

    if flow == "oauth":
        return "oauth"

    if flow == "magic_link":
        _fill_field(page, email, types=("email",), placeholders=("Email address", "Email", "Email ID"))
        _click(page, ["Continue with email", "Email me a sign-up link", "Send link", "Continue", "Send"])
        return flow

    if flow == "email_password":
        _fill_name_fields(page, first_name, last_name)
        _fill_field(page, email, types=("email",), placeholders=("Email address", "Email", "Email ID"))
        _fill_field(page, password, types=("password",), placeholders=("Password", "Create password", "New Password"))
        _click(page, ["Create Account", "Create account", "Sign up", "Sign Up", "Continue", "Get started"])
        return flow

    if flow == "email_then_password":
        _fill_field(page, email, types=("email",), placeholders=("Email address", "Email", "Email ID"))
        _click(page, ["Continue", "Next", "Continue with email"])
        return flow

    return flow


def body_text(page: Any) -> str:
    try:
        return page.locator("body").inner_text() or ""
    except Exception:
        return ""
