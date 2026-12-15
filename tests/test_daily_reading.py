from types import SimpleNamespace

from insight_os.app import daily_reading
from insight_os.app.store import AppStore


def test_guide_is_cached_per_source_text_and_does_not_replace_original(tmp_path, monkeypatch):
    store = AppStore(tmp_path)
    calls = []
    class Model:
        def generate_json(self, model, prompt):
            calls.append(prompt)
            return {"items": [{"id": "0", "title_zh": "研究笔记", "summary_zh": "作者介绍了训练方法。"}]}

    monkeypatch.setattr(daily_reading.providers, "resolve_runtime",
                        lambda config: (SimpleNamespace(model="test"), Model()))
    item = {"id": "a", "title": "Notes", "summary": "How we train."}
    boards = {"blogs": {"items": [item]}}
    daily_reading.enrich_daily_reading(store, tmp_path, boards)
    daily_reading.enrich_daily_reading(store, tmp_path, boards)
    daily_reading.apply_cached_reading(store, boards)
    assert len(calls) == 1 and item["title"] == "Notes" and item["title_zh"] == "研究笔记"
    changed = {"blogs": {"items": [{**item, "summary": "Updated source."}]}}
    del changed["blogs"]["items"][0]["title_zh"]
    del changed["blogs"]["items"][0]["summary_zh"]
    assert "title_zh" not in daily_reading.apply_cached_reading(store, changed)["blogs"]["items"][0]


def test_unavailable_summary_does_not_block_source_or_repeat_requests(tmp_path, monkeypatch):
    store = AppStore(tmp_path)
    calls = []
    class Model:
        def generate_json(self, model, prompt):
            calls.append(prompt)
            raise TimeoutError()

    monkeypatch.setattr(daily_reading.providers, "resolve_runtime",
                        lambda config: (SimpleNamespace(model="test"), Model()))
    item = {"id": "repo", "title": "acme/testing", "summary": "Test runner"}
    boards = {"github": {"items": [item]}}
    for _ in range(2):
        daily_reading.enrich_daily_reading(store, tmp_path, boards)
    assert len(calls) == 1 and daily_reading.apply_cached_reading(store, boards)["github"]["items"] == [item]
    assert "summary_zh" not in item
