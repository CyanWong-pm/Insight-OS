from insight_os.app.quotations import bind_source_quotes, source_passages


def test_passages_are_stable_bounded_literal_substrings():
    text = "Product task and mechanism. " * 21 + "\nFree\n$0\nper month\n" + "Exact quoted details. " * 20
    first = source_passages("S1", text)
    assert first == source_passages("S1", text)
    assert len(first) > 3
    assert len({part["id"] for part in first}) == len(first)
    for part in first:
        assert part["text"] in text
        assert 12 <= len(part["text"]) <= 220


def test_binding_uses_only_explicit_matching_source_ids_and_does_not_mutate_raw():
    sources = [{"id": "S1", "excerpt": "The original source says a documented product capability."}, {"id": "S2", "excerpt": "A different source records a different claim."}]
    raw = {"claims": [{"source_ids": ["S1"], "source_quote_ids": {"S1": "S1-Q1"}, "source_quotes": {"S1": "Invented text"}}]}
    result = bind_source_quotes(raw, sources)
    assert result["claims"][0]["source_quotes"]["S1"] == sources[0]["excerpt"]
    assert raw["claims"][0]["source_quotes"]["S1"] == "Invented text"
    for bad in ({"S1": "S2-Q1"}, {"S1": "S1-Q999"}, {"S1": "S1-Q1", "S2": "S2-Q1"}):
        raw["claims"][0]["source_quote_ids"] = bad
        assert bind_source_quotes(raw, sources)["claims"][0]["source_quotes"] == {}


def test_legacy_exact_quotes_remain_supported_and_malformed_output_is_safe():
    value = {"claims": [{"source_quotes": {"S1": "literal preserved"}}]}
    assert bind_source_quotes(value, []) == value
    assert bind_source_quotes(["invalid response"], []) == ["invalid response"]
    assert bind_source_quotes({"claims": [{"source_ids": ["S1"], "source_quote_ids": []}]}, [])["claims"][0]["source_quotes"] == {}


def test_short_terminal_caveat_is_not_lost():
    text = "A" * 280 + "Not safe."
    passages = source_passages("S1", text)
    assert "Not safe." in passages[-1]["text"]
    assert "".join(part["text"] for part in passages) == text
