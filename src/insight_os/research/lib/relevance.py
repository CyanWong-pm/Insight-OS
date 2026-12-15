from __future__ import annotations

import re


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _has_cjk(value: str) -> bool:
    return bool(_CJK_RE.search(value))


STOPWORDS = frozenset({
    "the", "a", "an", "to", "for", "how", "is", "in", "of", "on", "and", "with",
    "from", "by", "at", "this", "that", "it", "my", "your", "i", "me", "we",
    "you", "what", "are", "do", "can", "its", "be", "or", "not", "no", "so",
    "if", "but", "about", "all", "just", "get", "has", "have", "was", "will",
    "的", "了", "在", "是", "我", "有", "和", "就", "不", "人", "都", "一", "上",
    "也", "到", "说", "要", "去", "你", "会", "着", "没有", "看", "好", "自己",
    "这", "他", "她", "很", "么",
})

SYNONYMS = {
    "ai": {"artificial", "intelligence", "人工智能", "机器学习", "深度学习"},
    "artificial": {"ai", "intelligence"},
    "intelligence": {"ai", "artificial"},
    "ml": {"machine", "learning"},
    "machine": {"ml", "learning"},
    "learning": {"ml", "machine"},
    "js": {"javascript"},
    "javascript": {"js"},
    "ts": {"typescript"},
    "typescript": {"ts"},
    "react": {"reactjs"},
    "reactjs": {"react"},
    "vue": {"vuejs"},
    "vuejs": {"vue"},
    "人工智能": {"ai", "机器学习", "深度学习"},
    "机器学习": {"ai", "人工智能", "深度学习"},
    "深度学习": {"ai", "人工智能", "机器学习"},
}

LOW_SIGNAL_QUERY_TOKENS = frozenset({
    "advice", "animation", "animations", "best", "chance", "chances", "code",
    "compare", "comparison", "differences", "explain", "guide", "guides", "how",
    "latest", "news", "odds", "opinion", "opinions", "prediction", "predictions",
    "probability", "probabilities", "prompt", "prompting", "prompts", "rate",
    "review", "reviews", "thoughts", "tip", "tips", "tutorial", "tutorials",
    "update", "updates", "use", "using", "versus", "vs", "worth", "建议", "推荐",
    "教程", "评测", "对比", "最新", "消息", "更新", "分享", "经验",
})


def _keep_token(word: str) -> bool:
    if not word or word in STOPWORDS:
        return False
    return True if _has_cjk(word) else len(word) > 1


def _expand_synonyms(tokens: set[str]) -> set[str]:
    expanded = set(tokens)
    for token in tokens:
        expanded.update(SYNONYMS.get(token, set()))
    return expanded


def tokenize(text: str) -> set[str]:
    lower = text.lower()
    if _has_cjk(lower):
        try:
            import jieba

            return _expand_synonyms({word for word in jieba.cut(lower) if _keep_token(word)})
        except ImportError:
            tokens: set[str] = set()
            for word in re.sub(r"[^\w\s]", " ", lower).split():
                if _has_cjk(word):
                    tokens.update(ch for ch in word if _keep_token(ch))
                elif _keep_token(word):
                    tokens.add(word)
            return _expand_synonyms(tokens)
    words = re.sub(r"[^\w\s]", " ", lower).split()
    return _expand_synonyms({word for word in words if _keep_token(word)})


def _normalize_phrase(text: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


class PreparedQuery:
    __slots__ = ("raw", "q_tokens", "informative_q_tokens", "normalized_phrase")

    def __init__(self, query: str) -> None:
        self.raw = query
        self.q_tokens = tokenize(query)
        informative = {token for token in self.q_tokens if token not in LOW_SIGNAL_QUERY_TOKENS}
        self.informative_q_tokens = informative or self.q_tokens
        self.normalized_phrase = _normalize_phrase(query)


def _as_prepared(query: str | PreparedQuery) -> PreparedQuery:
    return query if isinstance(query, PreparedQuery) else PreparedQuery(query)


def token_overlap_relevance(
    query: str | PreparedQuery,
    text: str,
    hashtags: list[str] | None = None,
) -> float:
    prepared = _as_prepared(query)
    q_tokens = prepared.q_tokens
    combined = f"{text} {' '.join(hashtags or [])}".strip()
    t_tokens = tokenize(combined)
    for tag in hashtags or []:
        tag_lower = tag.lower()
        for query_token in q_tokens:
            if query_token in tag_lower and query_token != tag_lower:
                t_tokens.add(query_token)
    if not q_tokens:
        return 0.5
    overlap_tokens = q_tokens & t_tokens
    if not overlap_tokens:
        return 0.0
    informative = prepared.informative_q_tokens
    coverage = len(overlap_tokens) / len(q_tokens)
    informative_overlap = len(informative & t_tokens) / len(informative)
    precision = len(overlap_tokens) / (min(len(t_tokens), len(q_tokens) + 4) or 1)
    phrase_bonus = 0.0
    if prepared.normalized_phrase and prepared.normalized_phrase in _normalize_phrase(combined):
        phrase_bonus = 0.12 if len(prepared.normalized_phrase.split()) > 1 else 0.16
    base = 0.55 * (coverage ** 1.35) + 0.25 * informative_overlap + 0.20 * precision
    if informative and not (informative & t_tokens):
        return round(min(0.24, base), 2)
    return round(min(1.0, base + phrase_bonus), 2)
