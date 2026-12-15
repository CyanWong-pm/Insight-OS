from __future__ import annotations

import re
from typing import FrozenSet


_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _has_cjk(value: str) -> bool:
    return bool(_CJK_RE.search(value))


PREFIXES = [
    "what are the best",
    "what is the best",
    "what are the latest",
    "what are people saying about",
    "what do people think about",
    "how do i use",
    "how to use",
    "how to",
    "what are",
    "what is",
    "tips for",
    "best practices for",
    "大家怎么看",
    "如何使用",
    "推荐一下",
    "最好的",
    "最新的",
    "怎么用",
    "什么是",
]

SUFFIXES = [
    "prompting techniques",
    "prompting tips",
    "best practices",
    "use cases",
    "prompt techniques",
    "最佳实践",
    "使用案例",
    "使用教程",
    "入门指南",
]

NOISE_WORDS = frozenset({
    "a", "an", "the", "is", "are", "was", "were", "and", "or", "of", "in", "on",
    "for", "with", "about", "to", "how", "what", "which", "who", "why", "when",
    "where", "does", "should", "could", "would", "best", "top", "latest", "new",
    "news", "update", "updates", "trending", "hot", "popular", "viral", "guide",
    "tutorial", "recommendations", "advice", "review", "reviews", "usecases",
    "examples", "comparison", "versus", "vs", "plugin", "plugins", "skill",
    "skills", "tool", "tools", "prompt", "prompts", "prompting", "techniques",
    "tips", "using", "uses", "use", "people", "saying", "think", "said", "lately",
    "的", "了", "在", "是", "我", "有", "和", "就", "不", "人", "都", "一", "上",
    "也", "到", "说", "要", "去", "你", "会", "着", "没有", "看", "好", "自己",
    "这", "他", "她", "很", "么", "什么", "怎么", "如何", "最好", "推荐", "最新",
    "最近", "那些", "哪些", "为什么",
})


def _tokenize_for_noise(text: str) -> list[str]:
    if _has_cjk(text):
        try:
            import jieba

            return list(jieba.cut(text))
        except ImportError:
            tokens: list[str] = []
            for segment in re.split(r"\s+", text.strip()):
                if _has_cjk(segment):
                    tokens.extend(list(segment))
                elif segment:
                    tokens.append(segment)
            return tokens
    return text.split()


def extract_core_subject(
    topic: str,
    *,
    noise: FrozenSet[str] | None = None,
    max_words: int | None = None,
    strip_suffixes: bool = False,
) -> str:
    text = topic.strip().lower()
    if not text:
        return text
    for prefix in sorted(PREFIXES, key=len, reverse=True):
        if _has_cjk(prefix):
            if text.startswith(prefix):
                text = text[len(prefix):].strip()
                break
        elif text.startswith(prefix + " "):
            text = text[len(prefix):].strip()
            break
    if strip_suffixes:
        for suffix in sorted(SUFFIXES, key=len, reverse=True):
            if _has_cjk(suffix):
                if text.endswith(suffix):
                    text = text[:-len(suffix)].strip()
                    break
            elif text.endswith(" " + suffix):
                text = text[:-len(suffix)].strip()
                break
    noise_set = noise if noise is not None else NOISE_WORDS
    filtered = [word for word in _tokenize_for_noise(text) if word.lower() not in noise_set]
    if max_words is not None and filtered:
        filtered = filtered[:max_words]
    result = " ".join(filtered) if filtered else text
    return result.rstrip("?!.") if max_words is None else (result or topic.lower().strip())


def extract_compound_terms(topic: str) -> list[str]:
    terms: list[str] = []
    terms.extend(match.group() for match in re.finditer(r"\b\w+-\w+(?:-\w+)*\b", topic))
    terms.extend(match.group() for match in re.finditer(r"(?:[A-Z][a-z]+\s+){1,}[A-Z][a-z]+", topic))
    terms.extend(match.group() for match in re.finditer(r"[\u4e00-\u9fff]{2,}", topic))
    return terms
