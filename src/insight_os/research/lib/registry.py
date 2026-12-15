from __future__ import annotations

from insight_os.research.lib.cn.douyin import DouyinSource
from insight_os.research.lib.cn.xiaohongshu import XiaohongshuSource
from insight_os.research.lib.intl.bluesky import BlueskySource
from insight_os.research.lib.intl.digg import DiggSource
from insight_os.research.lib.intl.instagram import InstagramSource
from insight_os.research.lib.intl.perplexity import PerplexitySource
from insight_os.research.lib.intl.pinterest import PinterestSource
from insight_os.research.lib.intl.polymarket import PolymarketSource
from insight_os.research.lib.intl.producthunt import ProductHuntSource
from insight_os.research.lib.intl.reddit import RedditSource
from insight_os.research.lib.intl.threads import ThreadsSource
from insight_os.research.lib.intl.tiktok import TikTokSource
from insight_os.research.lib.intl.web import WebSource
from insight_os.research.lib.intl.x import XSource
from insight_os.research.lib.intl.youtube import YouTubeSource
from insight_os.research.lib.native.arxiv import ArxivSource
from insight_os.research.lib.native.github import GitHubSource
from insight_os.research.lib.native.hackernews import HackerNewsSource
from insight_os.research.lib.source import ResearchSource


def create_default_registry() -> dict[str, ResearchSource]:
    return {
        "github": GitHubSource(),
        "arxiv": ArxivSource(),
        "hackernews": HackerNewsSource(),
        "reddit": RedditSource(),
        "x": XSource(),
        "youtube": YouTubeSource(),
        "tiktok": TikTokSource(),
        "instagram": InstagramSource(),
        "polymarket": PolymarketSource(),
        "producthunt": ProductHuntSource(),
        "digg": DiggSource(),
        "threads": ThreadsSource(),
        "pinterest": PinterestSource(),
        "bluesky": BlueskySource(),
        "perplexity": PerplexitySource(),
        "web": WebSource(),
        "xiaohongshu": XiaohongshuSource(),
        "douyin": DouyinSource(),
    }
