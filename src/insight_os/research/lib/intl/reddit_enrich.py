from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from insight_os.research.lib import http


class RedditRateLimitError(Exception):
    """Raised when Reddit returns HTTP 429."""


def extract_reddit_path(url: str) -> str | None:
    parsed = urlparse(url)
    if "reddit.com" not in parsed.netloc:
        return None
    return parsed.path


def fetch_thread_data(
    url: str,
    mock_data: dict[str, Any] | None = None,
    timeout: int = 30,
    retries: int = 3,
) -> Any | None:
    if mock_data is not None:
        return mock_data
    path = extract_reddit_path(url)
    if not path:
        return None
    try:
        return http.get_reddit_json(path, timeout=timeout, retries=retries)
    except http.HTTPError as exc:
        if exc.status_code == 429:
            raise RedditRateLimitError(f"Reddit rate limited (429) fetching {url}") from exc
        return None


def parse_thread_data(data: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"submission": None, "comments": []}
    if not isinstance(data, list) or not data:
        return result
    submission_listing = data[0]
    if isinstance(submission_listing, dict):
        children = submission_listing.get("data", {}).get("children", [])
        if children:
            sub_data = children[0].get("data", {})
            result["submission"] = {
                "score": sub_data.get("score"),
                "num_comments": sub_data.get("num_comments"),
                "upvote_ratio": sub_data.get("upvote_ratio"),
                "created_utc": sub_data.get("created_utc"),
                "permalink": sub_data.get("permalink"),
                "title": sub_data.get("title"),
                "selftext": (sub_data.get("selftext") or "")[:500],
            }
    if len(data) >= 2 and isinstance(data[1], dict):
        children = data[1].get("data", {}).get("children", [])
        for child in children:
            if not isinstance(child, dict) or child.get("kind") != "t1":
                continue
            c_data = child.get("data", {})
            body = c_data.get("body")
            if not body:
                continue
            result["comments"].append(
                {
                    "score": c_data.get("score", 0),
                    "created_utc": c_data.get("created_utc"),
                    "author": c_data.get("author", "[deleted]"),
                    "body": body[:300],
                    "permalink": c_data.get("permalink"),
                }
            )
    return result


def get_top_comments(comments: list[dict[str, Any]], limit: int = 10) -> list[dict[str, Any]]:
    valid = [comment for comment in comments if comment.get("author") not in {"[deleted]", "[removed]"}]
    return sorted(valid, key=lambda comment: comment.get("score", 0), reverse=True)[:limit]
