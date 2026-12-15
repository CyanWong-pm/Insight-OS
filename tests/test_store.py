from datetime import datetime, timezone
import json

from insight_os.research.lib.schema import EvidenceItem, Provenance, ResearchQuery, ResearchRun, SourceResult
from insight_os.research.lib.store import build_run_record, iter_run_records, save_run


def _sample_run() -> ResearchRun:
    timestamp = datetime(2026, 7, 1, 12, 0, tzinfo=timezone.utc)
    item = EvidenceItem(
        title="native research",
        summary="merged source evidence",
        source="github",
        score=81,
        provenance=Provenance(
            source="github",
            url="https://github.com/example/repo",
            retrieved_at=timestamp,
            external_id="example/repo",
        ),
    )
    return ResearchRun(
        query=ResearchQuery(topic="last30days native research", sources=["github"]),
        started_at=timestamp,
        finished_at=timestamp,
        results=[SourceResult(source="github", items=[item])],
    )


def test_build_run_record_keeps_research_payload():
    stored_at = datetime(2026, 7, 1, 12, 1, tzinfo=timezone.utc)
    record = build_run_record(_sample_run(), stored_at=stored_at)

    assert record["run_id"].startswith("run_")
    assert record["stored_at"] == "2026-07-01T12:01:00+00:00"
    assert record["query"]["topic"] == "last30days native research"
    assert record["items"][0]["provenance"]["external_id"] == "example/repo"


def test_save_run_appends_jsonl_and_iterates_records(tmp_path):
    stored_at = datetime(2026, 7, 1, 12, 1, tzinfo=timezone.utc)
    run = _sample_run()

    first = save_run(run, tmp_path, stored_at=stored_at)
    second = save_run(run, tmp_path, stored_at=stored_at)

    assert first.path == tmp_path / "2026-07-01.jsonl"
    assert second.path == first.path

    lines = first.path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert json.loads(lines[0])["query"]["sources"] == ["github"]

    records = list(iter_run_records(tmp_path))
    assert [record["run_id"] for record in records] == [first.run_id, second.run_id]
