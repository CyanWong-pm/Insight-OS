import base64
import json

import pytest

from insight_os.research.lib.llm import providers


def test_deepseek_vision_sends_actual_pixels_and_returns_json(monkeypatch):
    calls = []
    def post(url, payload, headers, **kwargs):
        calls.append((url, payload, headers))
        return {"choices": [{"message": {"content": json.dumps({"result": "accepted", "content_role": "official_demo", "reasons": ["画面包含任务与结果"]})}}]}
    monkeypatch.setattr(providers, "_post_json", post)
    client = providers.DeepSeekClient("synthetic-test-key")
    pixels = b"synthetic-image-bytes"
    result = client.generate_image_json("deepseek-flash", "检查图像内容", pixels)
    assert result["result"] == "accepted"
    url, payload, headers = calls[0]
    assert url == "https://api.deepseek.com/chat/completions"
    assert headers["Authorization"] == "Bearer synthetic-test-key"
    parts = payload["messages"][0]["content"]
    assert parts[0]["type"] == "text" and parts[0]["text"].startswith("检查图像内容")
    assert "json" in parts[0]["text"].lower()
    assert parts[1]["image_url"]["url"] == "data:image/png;base64," + base64.b64encode(pixels).decode()
    assert payload["thinking"] == {"type": "disabled"}
    assert payload["response_format"] == {"type": "json_object"}


def test_deepseek_vision_rejects_empty_response(monkeypatch):
    monkeypatch.setattr(providers, "_post_json", lambda *args, **kwargs: {"choices": []})
    with pytest.raises(RuntimeError, match="no choices"):
        providers.DeepSeekClient("synthetic").generate_image_json("deepseek-flash", "检查", b"pixels")


def test_deepseek_json_mode_accepts_localized_prompt_without_json_word(monkeypatch):
    def post(url, payload, headers, **kwargs):
        assert payload["response_format"] == {"type": "json_object"}
        assert "json" in payload["messages"][0]["content"].lower()
        return {"choices": [{"message": {"content": '{"ok":true}'}}]}
    monkeypatch.setattr(providers, "_post_json", post)
    assert providers.DeepSeekClient("synthetic").generate_json("deepseek-flash", "返回结构化产品介绍") == {"ok": True}
