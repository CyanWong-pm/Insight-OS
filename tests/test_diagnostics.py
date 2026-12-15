from insight_os.research.lib.diagnostics import diagnose_sources
from insight_os.research.lib.registry import create_default_registry


def test_diagnose_native_sources():
    diagnostics = diagnose_sources(create_default_registry(), ["github", "arxiv"])
    by_source = {diagnostic.source: diagnostic for diagnostic in diagnostics}

    assert by_source["github"].engine == "native"
    assert by_source["github"].status in {"ok", "degraded"}
    assert by_source["arxiv"].engine == "native"
    assert by_source["arxiv"].status == "ok"


def test_diagnose_unknown_source():
    diagnostics = diagnose_sources(create_default_registry(), ["missing"])

    assert diagnostics[0].source == "missing"
    assert diagnostics[0].status == "unknown"


def test_diagnose_producthunt_requires_token(monkeypatch):
    monkeypatch.setattr("insight_os.research.lib.diagnostics.get_research_config", lambda: {})

    diagnostics = diagnose_sources(create_default_registry(), ["producthunt"])

    assert diagnostics[0].source == "producthunt"
    assert diagnostics[0].status == "error"
    assert diagnostics[0].missing_config == ["PRODUCTHUNT_ACCESS_TOKEN", "PRODUCTHUNT_TOKEN"]
