from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError as UrlHTTPError

from insight_os.research.lib.http import HTTPError
from insight_os.research.lib.schema import CollectionStatus


@dataclass
class RouteFailures:
    """Preserve failed routes when another search provider is tried."""

    failures: list[tuple[CollectionStatus, str]] = field(default_factory=list)

    def search(self, label: str, fetch: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]]:
        try:
            return fetch()
        except (UrlHTTPError, HTTPError) as exc:
            code = exc.code if isinstance(exc, UrlHTTPError) else exc.status_code
            if code == 401:
                self.failures.append(("login_required", f"{label}需要重新授权"))
            elif code == 429:
                self.failures.append(("rate_limited", f"{label}请求受限，请稍后重试"))
            else:
                self.failures.append(("failed", f"{label}请求失败"))
        except Exception:
            # Exceptions may contain full URLs with API keys, or upstream response bodies.
            self.failures.append(("failed", f"{label}请求失败或响应无法识别"))
        return []

    def outcome(self, has_items: bool) -> tuple[CollectionStatus | None, str | None]:
        if not self.failures:
            return None, None
        status = "partial" if has_items else self.failures[0][0]
        return status, "；".join(message for _, message in self.failures)
