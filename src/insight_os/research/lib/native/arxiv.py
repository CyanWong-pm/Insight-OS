from __future__ import annotations

from datetime import datetime
from urllib.parse import quote_plus
from xml.etree import ElementTree

from insight_os.research.lib.normalize import infer_date_confidence
from insight_os.research.lib.scoring import score_arxiv_paper
from insight_os.research.lib.schema import Engagement, EvidenceItem, Provenance, ResearchQuery, SourceResult, utc_now
from insight_os.research.lib.http import get_text


ATOM = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}


class ArxivSource:
    name = "arxiv"

    def search(self, query: ResearchQuery) -> SourceResult:
        search_query = quote_plus(f'all:"{query.topic}"')
        url = (
            "https://export.arxiv.org/api/query"
            f"?search_query={search_query}&sortBy=submittedDate&sortOrder=descending"
            f"&max_results={query.limit}"
        )
        xml_text = get_text(url, headers={"User-Agent": "Insight-OS/0.1"})
        root = ElementTree.fromstring(xml_text)
        retrieved_at = utc_now()
        items: list[EvidenceItem] = []
        for entry in root.findall("atom:entry", ATOM):
            entry_id = _text(entry, "atom:id")
            title = " ".join((_text(entry, "atom:title") or "Arxiv paper").split())
            summary = " ".join((_text(entry, "atom:summary") or "").split())
            published = _parse_datetime(_text(entry, "atom:published"))
            authors = [_text(author, "atom:name") for author in entry.findall("atom:author", ATOM)]
            categories = [
                category.attrib.get("term", "")
                for category in entry.findall("atom:category", ATOM)
                if category.attrib.get("term")
            ]
            arxiv_id = entry_id.rsplit("/", 1)[-1] if entry_id else None
            score = score_arxiv_paper(
                published_at=published,
                author_count=len([author for author in authors if author]),
                category_count=len(categories),
            )
            items.append(
                EvidenceItem(
                    title=title,
                    summary=summary[:500],
                    source=self.name,
                    score=score,
                    tags=categories,
                    engagement=Engagement(
                        authors=len([author for author in authors if author]),
                        categories=len(categories),
                    ),
                    relevance=0.8,
                    provenance=Provenance(
                        source=self.name,
                        url=entry_id,
                        retrieved_at=retrieved_at,
                        published_at=published,
                        external_id=arxiv_id,
                        author=", ".join(author for author in authors if author) or None,
                        date_confidence=infer_date_confidence(published),
                        raw={
                            "authors": authors,
                            "categories": categories,
                            "pdf_url": f"https://arxiv.org/pdf/{arxiv_id}" if arxiv_id else None,
                        },
                    ),
                )
            )
        return SourceResult(source=self.name, items=items)


def _text(element: ElementTree.Element, path: str) -> str:
    child = element.find(path, ATOM)
    return child.text.strip() if child is not None and child.text else ""


def _parse_datetime(value: str) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))
