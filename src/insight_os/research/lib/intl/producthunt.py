from __future__ import annotations

import html
import re
from datetime import datetime, timezone
from typing import Any

from insight_os.research.lib.config import get_config_value
from insight_os.research.lib.http import HTTPError, post
from insight_os.research.lib.normalize import infer_date_confidence, parse_datetime
from insight_os.research.lib.relevance import token_overlap_relevance
from insight_os.research.lib.schema import (
    Engagement,
    EvidenceItem,
    Provenance,
    ResearchQuery,
    SourceResult,
    utc_now,
)


PRODUCTHUNT_GRAPHQL_URL = "https://api.producthunt.com/v2/api/graphql"
PRODUCTHUNT_DAILY_LIMIT = 50

_POST_NODES = """
    nodes {
      id
      name
      tagline
      description
      url
      website
      votesCount
      commentsCount
      reviewsCount
      reviewsRating
      createdAt
      featuredAt
      dailyRank
      weeklyRank
      monthlyRank
      thumbnail {
        url
      }
      media {
        type
        url
        videoUrl
      }
      user {
        username
        name
      }
      topics(first: 5) {
        nodes {
          name
          slug
        }
      }
      makers {
        username
        name
      }
      comments(first: 5, order: VOTES_COUNT) {
        nodes {
          id
          body
          url
          votesCount
          createdAt
          user {
            username
            name
          }
          replies(first: 2, order: VOTES_COUNT) {
            nodes {
              id
              body
              url
              votesCount
              createdAt
              user {
                username
                name
              }
            }
          }
        }
      }
    }
"""
PRODUCTHUNT_POSTS_QUERY = """
query ProductHuntPosts($first: Int!, $postedAfter: DateTime, $postedBefore: DateTime) {
  posts(first: $first, postedAfter: $postedAfter, postedBefore: $postedBefore, order: VOTES) {
""" + _POST_NODES + """
  }
}
"""
PRODUCTHUNT_DAILY_QUERY = """
query DailyFeatured($first: Int!, $after: String, $postedAfter: DateTime!, $postedBefore: DateTime!) {
  posts(first: $first, after: $after, postedAfter: $postedAfter, postedBefore: $postedBefore,
        featured: true, order: RANKING) {
    pageInfo { hasNextPage endCursor }
""" + _POST_NODES + """
  }
}
"""


class ProductHuntSource:
    name = "producthunt"

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = config or {}

    def search(self, query: ResearchQuery) -> SourceResult:
        token = (self.config.get("PRODUCTHUNT_ACCESS_TOKEN") or self.config.get("PRODUCTHUNT_TOKEN") or _access_token())
        if not token:
            return SourceResult(
                source=self.name,
                error="PRODUCTHUNT_ACCESS_TOKEN is required for Product Hunt API",
            )

        posted_after, posted_before = _date_window(query.days)
        posted_after = self.config.get("PRODUCTHUNT_POSTED_AFTER") or posted_after
        posted_before = self.config.get("PRODUCTHUNT_POSTED_BEFORE") or posted_before
        if self.config.get("daily_product_top"):
            return self._featured(query, token, posted_after, posted_before)
        fetch_limit = min(max(query.limit * 5, 20), 50)
        payload = {
            "query": PRODUCTHUNT_POSTS_QUERY,
            "variables": {
                "first": fetch_limit,
                "postedAfter": posted_after,
                "postedBefore": posted_before,
            },
        }
        try:
            data = post(
                PRODUCTHUNT_GRAPHQL_URL,
                json_data=payload,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                },
                timeout=30,
            )
        except HTTPError as exc:
            return SourceResult(source=self.name, error=f"Product Hunt API error: {exc}")

        errors = data.get("errors")
        if errors:
            message = "; ".join(
                str(error.get("message") or error)
                for error in errors
                if isinstance(error, dict)
            )
            return SourceResult(source=self.name, error=f"Product Hunt GraphQL error: {message or errors}")

        nodes = (((data.get("data") or {}).get("posts") or {}).get("nodes") or [])
        items = [_item_from_post(node, query.topic) for node in nodes if isinstance(node, dict)]
        items = [item for item in items if item is not None]
        items.sort(
            key=lambda item: (
                item.relevance,
                item.engagement.score or 0,
                item.engagement.num_comments or 0,
            ),
            reverse=True,
        )
        return SourceResult(source=self.name, items=items[: query.limit])

    def _featured(self, query: ResearchQuery, token: str, start: str, end: str) -> SourceResult:
        """Keep the API's featured ordering, even if a later page fails."""
        remaining = min(query.limit, PRODUCTHUNT_DAILY_LIMIT)
        items = []
        cursor = None
        headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
        # Keep the nested comments/media query bounded and never retry a 429.
        for _ in range(3):
            first = min(20, remaining)
            payload = {"query": PRODUCTHUNT_DAILY_QUERY,
                       "variables": {"first": first, "after": cursor, "postedAfter": start, "postedBefore": end}}
            try:
                data = post(PRODUCTHUNT_GRAPHQL_URL, json_data=payload, headers=headers,
                            timeout=12, retries=1, max_429_retries=1)
            except HTTPError as exc:
                error = "Product Hunt HTTP 429" if exc.status_code == 429 else "Product Hunt request failed"
                return SourceResult(source=self.name, items=items, error=error)
            posts = (data.get("data") or {}).get("posts") or {}
            if not isinstance(posts.get("nodes"), list) or data.get("errors"):
                return SourceResult(source=self.name, items=items, error="Invalid Product Hunt response")
            nodes = posts["nodes"][:first]
            for node in nodes:
                if isinstance(node, dict) and (item := _item_from_post(node, query.topic)):
                    items.append(item)
            remaining -= len(nodes)
            page = posts.get("pageInfo") or {}
            if not page.get("hasNextPage"):
                return SourceResult(source=self.name, items=items)
            if remaining <= 0:
                return SourceResult(source=self.name, items=items, status="partial")
            if not nodes or not page.get("endCursor") or page["endCursor"] == cursor:
                break
            cursor = page["endCursor"]
        return SourceResult(source=self.name, items=items, error="Incomplete Product Hunt pagination")


def _access_token() -> str:
    return get_config_value("PRODUCTHUNT_ACCESS_TOKEN") or get_config_value("PRODUCTHUNT_TOKEN")


def _date_window(days: int) -> tuple[str, str]:
    now = datetime.now(timezone.utc)
    start = now.timestamp() - max(days, 1) * 86400
    posted_after = (
        datetime.fromtimestamp(start, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )
    posted_before = now.isoformat().replace("+00:00", "Z")
    return posted_after, posted_before


def _item_from_post(post_data: dict[str, Any], topic: str) -> EvidenceItem | None:
    post_id = _as_str(post_data.get("id"))
    name = _as_str(post_data.get("name")).strip()
    if not name:
        return None

    tagline = _as_str(post_data.get("tagline")).strip()
    description = _as_str(post_data.get("description")).strip()
    topics = _topics(post_data)
    topic_names = [topic.get("name", "") for topic in topics if topic.get("name")]
    topic_slugs = [topic.get("slug", "") for topic in topics if topic.get("slug")]
    combined = " ".join([name, tagline, description, *topic_names, *topic_slugs])
    relevance = token_overlap_relevance(topic, combined, hashtags=topic_names + topic_slugs)

    published = parse_datetime(_as_str(post_data.get("featuredAt"))) or parse_datetime(
        _as_str(post_data.get("createdAt"))
    )
    votes = _as_int(post_data.get("votesCount"))
    comments = _as_int(post_data.get("commentsCount"))
    url = _as_str(post_data.get("url") or post_data.get("website"))
    author = _author(post_data)
    makers = _makers(post_data)
    top_comments = _comments(post_data)
    comment_summary = _comment_summary(top_comments)
    summary = _build_summary(
        tagline=tagline,
        description=description,
        topics=topic_names,
        makers=makers,
        votes=votes,
        comments=comments,
        daily_rank=_as_int(post_data.get("dailyRank")),
        comment_summary=comment_summary,
    )
    retrieved_at = utc_now()
    raw = {
        "tagline": tagline,
        "description": description,
        "website": post_data.get("website"),
        "votes_count": votes,
        "comments_count": comments,
        "reviews_count": _as_int(post_data.get("reviewsCount")),
        "reviews_rating": post_data.get("reviewsRating"),
        "daily_rank": _as_int(post_data.get("dailyRank")),
        "weekly_rank": _as_int(post_data.get("weeklyRank")),
        "monthly_rank": _as_int(post_data.get("monthlyRank")),
        "thumbnail_url": (
            (post_data.get("thumbnail") or {}).get("url")
            if isinstance(post_data.get("thumbnail"), dict)
            else None
        ),
        "topics": topics,
        "media": post_data.get("media") or [],
        "makers": makers,
        "comments": top_comments,
        "comment_summary": comment_summary,
        "launch_summary": summary,
        "created_at": post_data.get("createdAt"),
        "featured_at": post_data.get("featuredAt"),
    }
    return EvidenceItem(
        title=name,
        summary=summary,
        source="producthunt",
        score=0.0,
        tags=topic_slugs or topic_names,
        engagement=Engagement(score=votes, num_comments=comments),
        relevance=relevance or 0.2,
        provenance=Provenance(
            source="producthunt",
            url=url,
            retrieved_at=retrieved_at,
            published_at=published,
            external_id=post_id,
            author=author,
            date_confidence=infer_date_confidence(published),
            raw=raw,
        ),
    )


def _topics(post_data: dict[str, Any]) -> list[dict[str, str]]:
    nodes = (
        ((post_data.get("topics") or {}).get("nodes") or [])
        if isinstance(post_data.get("topics"), dict)
        else []
    )
    topics: list[dict[str, str]] = []
    for node in nodes:
        if not isinstance(node, dict):
            continue
        name = _as_str(node.get("name")).strip()
        slug = _as_str(node.get("slug")).strip()
        if name or slug:
            topics.append({"name": name, "slug": slug})
    return topics


def _makers(post_data: dict[str, Any]) -> list[dict[str, str]]:
    makers = post_data.get("makers") or []
    if not isinstance(makers, list):
        return []
    out: list[dict[str, str]] = []
    for maker in makers:
        if not isinstance(maker, dict):
            continue
        if account := _user(maker):
            out.append(account)
    return out


def _comments(post_data: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = (
        ((post_data.get("comments") or {}).get("nodes") or [])
        if isinstance(post_data.get("comments"), dict)
        else []
    )
    comments: list[dict[str, Any]] = []
    for node in nodes:
        parsed = _comment(node)
        if parsed:
            comments.append(parsed)
    return comments


def _comment(node: object) -> dict[str, Any] | None:
    if not isinstance(node, dict):
        return None
    body = _clean_text(_as_str(node.get("body")))
    if not body:
        return None
    replies = []
    reply_nodes = (
        ((node.get("replies") or {}).get("nodes") or [])
        if isinstance(node.get("replies"), dict)
        else []
    )
    for reply in reply_nodes:
        parsed = _comment(reply)
        if parsed:
            replies.append(parsed)
    return {
        "id": _as_str(node.get("id")) or None,
        "body": body,
        "url": _as_str(node.get("url")) or None,
        "votes_count": _as_int(node.get("votesCount")),
        "created_at": node.get("createdAt"),
        "user": _user(node.get("user")),
        "replies": replies,
    }


def _user(value: object) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    # Product Hunt can mask multiple accounts with the very same literal.
    # Never use that marker to identify a maker or attribute a comment.
    username = public_account_text(value.get("username"))
    name = public_account_text(value.get("name"))
    if not username and not name:
        return None
    return {"username": username, "name": name}


def _author(post_data: dict[str, Any]) -> str | None:
    user = _user(post_data.get("user")) or {}
    return user.get("username") or user.get("name") or None


def public_account_text(value: object) -> str:
    text = _as_str(value).strip()
    return "" if text.casefold() in {"[redacted]", "[deleted]", "[hidden]"} else text


def _build_summary(
    *,
    tagline: str,
    description: str,
    topics: list[str],
    makers: list[dict[str, str]],
    votes: int | None,
    comments: int | None,
    daily_rank: int | None,
    comment_summary: str,
) -> str:
    parts: list[str] = []
    if tagline:
        parts.append(f"What it does: {tagline}")
    if description and description != tagline:
        parts.append(f"Details: {_snippet(description, 360)}")
    if topics:
        parts.append(f"Topics: {', '.join(topics[:5])}")
    maker_names = [maker.get("name") or maker.get("username") for maker in makers]
    maker_names = [name for name in maker_names if name]
    if maker_names:
        parts.append(f"Makers: {', '.join(maker_names[:4])}")
    signal = _launch_signal(votes=votes, comments=comments, daily_rank=daily_rank)
    if signal:
        parts.append(f"Launch signal: {signal}")
    if comment_summary:
        parts.append(f"Top comments: {comment_summary}")
    return _snippet(" ".join(parts) or tagline or description, 1400)


def _launch_signal(*, votes: int | None, comments: int | None, daily_rank: int | None) -> str:
    values: list[str] = []
    if daily_rank is not None:
        values.append(f"daily rank #{daily_rank}")
    if votes is not None:
        values.append(f"{votes} votes")
    if comments is not None:
        values.append(f"{comments} comments")
    return ", ".join(values)


def _comment_summary(comments: list[dict[str, Any]]) -> str:
    snippets: list[str] = []
    for comment in comments[:3]:
        user = comment.get("user") or {}
        handle = user.get("username") or user.get("name") or "unknown"
        votes = comment.get("votes_count")
        vote_text = f", {votes} votes" if votes is not None else ""
        snippets.append(f"@{handle}{vote_text}: {_snippet(_as_str(comment.get('body')), 180)}")
    return " | ".join(snippets)


def _clean_text(value: str) -> str:
    value = html.unescape(value)
    value = re.sub(r"<[^>]+>", " ", value)
    return " ".join(value.split())


def _snippet(value: str, limit: int) -> str:
    value = _clean_text(value)
    if len(value) <= limit:
        return value
    return value[: max(limit - 3, 0)].rstrip() + "..."


def _as_str(value: object) -> str:
    return "" if value is None else str(value)


def _as_int(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
