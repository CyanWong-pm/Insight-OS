import tarfile
from io import BytesIO

from insight_os.research.lib import pipeline as pipeline_module
from insight_os.research.lib.schema import EvidenceItem, Provenance, ResearchQuery, SourceResult, utc_now
from insight_os.research.lib.snapshot import (
    SnapshotContent,
    attach_snapshot,
    extract_arxiv_source_text,
    extract_article_text,
)


def _item(source: str = "wechat") -> EvidenceItem:
    return EvidenceItem(
        title="Agent article",
        summary="short snippet",
        source=source,
        score=88,
        provenance=Provenance(
            source=source,
            url="https://example.com/article",
            retrieved_at=utc_now(),
            external_id="article-1",
            raw={"payload": {"snippet": "short snippet"}},
        ),
    )


def test_attach_snapshot_writes_file_and_references_item(tmp_path, monkeypatch):
    def fake_fetch(item):
        return SnapshotContent(
            source=item.source,
            url=item.provenance.url,
            title=item.title,
            text="full article text",
            content_type="text/html",
        )

    monkeypatch.setattr("insight_os.research.lib.snapshot.fetch_snapshot_content", fake_fetch)

    item = _item()
    record = attach_snapshot(item, root=tmp_path)

    assert item.provenance.snapshot_id == record.snapshot_id
    assert item.provenance.raw["snapshot"]["snapshot_id"] == record.snapshot_id
    assert record.path.exists()
    assert "full article text" in record.path.read_text(encoding="utf-8")


def test_extract_article_text_prefers_wechat_content_block():
    html = """
    <html><body>
      <nav>noise</nav>
      <div id="js_content"><p>第一段正文</p><p>第二段正文</p></div>
    </body></html>
    """

    text = extract_article_text(html)

    assert "第一段正文" in text
    assert "第二段正文" in text


def test_extract_arxiv_source_text_reads_tex_archive():
    buffer = BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        data = b"\\section{Intro}\nThis is the paper body."
        info = tarfile.TarInfo("main.tex")
        info.size = len(data)
        archive.addfile(info, BytesIO(data))

    text = extract_arxiv_source_text(buffer.getvalue())

    assert "main.tex" in text
    assert "This is the paper body." in text


class ArxivLikeSource:
    name = "arxiv"

    def search(self, query: ResearchQuery) -> SourceResult:
        return SourceResult(source=self.name, items=[_item("arxiv")])


def test_pipeline_enriches_fulltext_sources(monkeypatch):
    calls = []

    def fake_enrich(results):
        calls.extend(result.source for result in results)

    monkeypatch.setattr(pipeline_module, "enrich_results_with_snapshots", fake_enrich)

    pipeline_module.ResearchPipeline({"arxiv": ArxivLikeSource()}).run(
        ResearchQuery(topic="agents", sources=["arxiv"])
    )

    assert calls == ["arxiv"]
