import copy
import json
from types import SimpleNamespace

import pytest

from insight_os.app import feedback_translation as ft
from insight_os.app.pipeline import PipelineCancelled


def comment(text="My plan costs $19. Does it support 2 agents?"):
    return {"source": "producthunt", "url": "https://producthunt.com/posts/tool#comment1", "text": text,
            "kind": "community_comment", "author_role": "unknown"}


class Model:
    def __init__(self, translation="我的套餐价格是19美元。它支持2个智能体吗？", cancelled=None):
        self.calls = 0
        self.translation = translation
        self.cancelled = cancelled
    def generate_json(self, model, prompt):
        self.calls += 1
        payload = json.loads(prompt.split("BEGIN_QUOTED_COMMENTS\n")[1].split("\nEND_QUOTED_COMMENTS")[0])
        if self.cancelled is not None:
            self.cancelled[0] = True
        return {"translations": [{"id": item["id"], "text_zh": self.translation} for item in payload]}


def run(tmp_path, monkeypatch, model, *, entries=None, cancelled=lambda: False, checkpoint=lambda _: None):
    monkeypatch.setattr(ft.providers, "resolve_runtime", lambda _: (SimpleNamespace(provider="test", model="test"), model))
    return ft.translate_feedback(candidate={"feedback": entries or [comment()]}, data_dir=tmp_path, config={},
        progress=lambda *_: None, checkpoint=checkpoint, saved_checkpoint={}, cancelled=cancelled)


def test_individual_translation_preserves_original_and_cache_survives_restart(tmp_path, monkeypatch):
    original = comment()
    model = Model()
    result = run(tmp_path, monkeypatch, model)
    item = result["feedback"][0]
    assert item["text"] == original["text"] and item["url"] == original["url"] and item["author_role"] == "unknown"
    assert item["translation"]["text_zh"].endswith("吗？") and ft.translated_feedback_ready(item)
    second = run(tmp_path, monkeypatch, None)
    assert second["feedback"] == result["feedback"] and model.calls == 1


def test_changed_comment_never_displays_old_translation_or_overwrites_raw_fields(tmp_path, monkeypatch):
    translated = run(tmp_path, monkeypatch, Model())["feedback"][0]
    changed = {**comment("A different question"), "translation": translated["translation"]}
    assert "translation" not in ft.sanitize_feedback(changed)
    merged = ft.merge_feedback_translations([comment("A different question")], [translated])
    assert "translation" not in merged[0] and merged[0]["text"] == "A different question"
    bad_source = copy.deepcopy(translated)
    bad_source["text"] = "Edited after translation"
    assert "translation" not in ft.merge_feedback_translations([comment()], [bad_source])[0]


def test_incorrect_numbers_fail_bounded_repair_without_fake_chinese(tmp_path, monkeypatch):
    model = Model("我的套餐价格是99美元，支持3个智能体。")
    result = run(tmp_path, monkeypatch, model)
    item = result["feedback"][0]
    assert model.calls == 2 and item["translation"]["status"] == "failed"
    assert not item["translation"].get("text_zh") and item["text"] == comment()["text"]


def test_cancellation_after_paid_response_keeps_completed_translation(tmp_path, monkeypatch):
    flag = [False]
    saved = []
    model = Model(cancelled=flag)
    with pytest.raises(PipelineCancelled):
        run(tmp_path, monkeypatch, model, cancelled=lambda: flag[0], checkpoint=saved.append)
    assert ft.translated_feedback_ready(saved[-1]["feedback"][0])
    restored = run(tmp_path, monkeypatch, None)
    assert ft.translated_feedback_ready(restored["feedback"][0]) and model.calls == 1


def test_comment_first_person_and_native_chinese_are_not_author_experience(tmp_path, monkeypatch):
    first_person = comment("I tried it and liked it.")
    translated = run(tmp_path, monkeypatch, Model("我试用了它，很喜欢。"), entries=[first_person])["feedback"][0]
    assert ft.translated_feedback_ready(translated) and translated["author_role"] == "unknown"
    chinese = comment("这个工具很好用，我想继续了解。")
    native = run(tmp_path, monkeypatch, None, entries=[chinese])["feedback"][0]
    assert native["translation"]["text_zh"] == chinese["text"] and native["translation"]["provider"] == "original"


def test_japanese_is_translated_and_emoji_keeps_original_without_model(tmp_path, monkeypatch):
    japanese = run(tmp_path, monkeypatch, Model("这是一个方便的功能。"), entries=[comment("これは便利な機能です")])["feedback"][0]
    assert japanese["translation"]["provider"] == "test" and ft.translated_feedback_ready(japanese)
    emoji = run(tmp_path, monkeypatch, None, entries=[comment("👍")])["feedback"][0]
    assert emoji["translation"]["text_zh"] == "👍" and ft.translated_feedback_ready(emoji)


def test_chinese_punctuation_does_not_make_preserved_url_a_new_link():
    assert ft._translation_error("请看 https://example.com/docs。", "See https://example.com/docs") is None
    assert ft._translation_error("请看 https://other.example/docs。", "See https://example.com/docs")


def test_natural_chinese_numeric_units_preserve_quantity_without_loosening_prices():
    source = "1M+ downloads, 3M+ videos, 4.8 rating, $19 a month in 2022."
    assert ft._translation_error("100万+次下载，300万+个视频，4.8分，2022年每月19美元。", source) is None
    assert ft._translation_error("1000万+次下载，300万+个视频，4.8分，2022年每月19美元。", source)
    assert ft._translation_error("我使用的是1.2.3版本。", "I am using version 1.2.3.") is None
