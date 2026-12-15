"""Small exact-window discovery adapter over the existing Reddit integration.

The general research adapter discards sub-day dates and external links, and
deliberately retains stale results when its date filter finds nothing. Discovery
must instead preserve both and fail honestly, so it reuses the existing HTTP
client, ScrapeCreators endpoint and normalizer without that research expansion.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Callable

from insight_os.research.lib.intl import http, reddit


class RedditDiscoveryError(RuntimeError):
    pass


def parse_time(value) -> datetime | None:
    try:
        if isinstance(value, (int, float)) or isinstance(value, str) and value.replace(".", "", 1).isdigit():
            return datetime.fromtimestamp(float(value), timezone.utc)
        if isinstance(value, str) and "T" in value:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed.astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError, OSError):
        pass
    return None


class RedditDiscoverySource:
    def __init__(self, config: dict | None = None):
        self.config = config or {}

    def search(self, *, window_start: datetime, window_end: datetime, cancelled: Callable[[], bool]) -> dict:
        token = self.config.get("SCRAPECREATORS_API_KEY") or self.config.get("SCRAPE_CREATORS_API_KEY")
        if cancelled():
            raise RedditDiscoveryError("采集已取消。")
        transport = "scrapecreators" if token else "public_json"
        try:
            if token:
                payload = http.get(reddit.SCRAPECREATORS_BASE + "/search",
                    headers=http.scrapecreators_headers(token),
                    params={"query": "AI (launched OR built OR release OR tool)", "sort": "new", "timeframe": "week"},
                    timeout=15, retries=1, max_429_retries=1)
                posts = payload.get("posts", payload.get("data", []))
                if isinstance(posts, dict):
                    posts = posts.get("posts", posts.get("children", []))
                if not isinstance(posts, list) or payload.get("error") or payload.get("success") is False:
                    raise RedditDiscoveryError("Reddit 数据服务未返回有效帖子列表，请检查来源配置。")
            else:
                payload = http.get("https://www.reddit.com/r/SideProject+SaaS+AITools/search.json",
                    headers={"User-Agent": "InsightOS/1.0 (local read-only product discovery)", "Accept": "application/json"},
                    params={"q": "AI", "sort": "new", "t": "week", "restrict_sr": "on", "limit": 100, "raw_json": 1},
                    timeout=15, retries=1, max_429_retries=1)
                data = payload.get("data")
                if not isinstance(data, dict) or not isinstance(data.get("children"), list):
                    raise RedditDiscoveryError("Reddit 公开接口未返回有效列表，可能要求认证。")
                posts = [child.get("data", {}) for child in data["children"] if isinstance(child, dict)]
        except http.HTTPError as exc:
            status = exc.status_code
            if status in {401, 403, 429}:
                raise RedditDiscoveryError(f"Reddit 读取被拒绝或限流（HTTP {status}）；未绕过限制，可配置已授权的数据来源后重试。") from None
            raise RedditDiscoveryError("Reddit 来源连接失败，请检查网络或已配置的数据服务后重试。") from None
        except RedditDiscoveryError:
            raise
        except Exception:
            raise RedditDiscoveryError("Reddit 来源返回异常，请检查连接或数据服务后重试。") from None
        selected = []
        excluded = 0
        for index, raw in enumerate(posts[:100]):
            if not isinstance(raw, dict):
                continue
            if isinstance(raw.get("data"), dict):
                raw = raw["data"]
            at = next((parse_time(raw[key]) for key in ("created_utc", "created_at", "createdAt", "created") if parse_time(raw.get(key))), None)
            if not at or not window_start <= at <= window_end:
                excluded += 1
                continue
            normalized = reddit._normalize_post(raw, index + 1)
            permalink = str(raw.get("permalink") or "")
            if permalink.startswith("/"):
                permalink = "https://www.reddit.com" + permalink
            if not permalink:
                permalink = str(raw.get("url") or "")
            selected.append({"id": str(raw.get("id") or normalized.get("reddit_id") or index),
                "title": str(raw.get("title") or ""), "selftext": str(raw.get("selftext") or raw.get("body") or "")[:10000],
                "url": str(raw.get("url_overridden_by_dest") or raw.get("link") or raw.get("url") or ""),
                "permalink": permalink, "created_at": at.isoformat(), "subreddit": normalized["subreddit"],
                "score": normalized["engagement"]["score"], "comments": normalized["engagement"]["num_comments"]})
        return {"posts": selected, "transport": transport, "received_count": len(posts), "excluded_time_count": excluded,
            "limitations": ["最多读取 100 条近期 AI 帖子样本，不代表 Reddit 全站覆盖；未知或不足小时精度的时间被排除。",
                             "帖子作者身份和实际使用经历未经独立核验，可能包含推广；没有据此制造用户共识。"]}
