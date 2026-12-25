"""The papers the publication annotates, as statements about works.

The annotation has an address of its own. `paper_url` belongs to the work.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from oc.bibliography.adapters import Copy, Link, Record, Stated
from oc.bibliography.identifiers import Identifier, from_url, parse
from oc.bibliography.library import Observation, Review
from oc.bibliography.reasons import BibliographyReason as R
from oc.core.canonical import digest_bytes
from oc.core.errors import OcError
from oc.engineering.scan import front_matter
from oc.engineering.yamlish import strings
from oc.index.site import SiteIndex

OWN_HOSTS = frozenset({"onconsensus.com", "www.onconsensus.com"})


@dataclass(frozen=True, slots=True)
class Paper:
    path: str
    local_url: str | None
    paper_url: str
    observation: Observation

    def to_dict(self) -> dict[str, Any]:
        record = self.observation.record
        return {
            "path": self.path,
            "local_url": self.local_url,
            "paper_url": self.paper_url,
            "identity": str(record.identity),
            "links": [{"relation": x.relation, "target": str(x.target)} for x in record.links],
            "digest": self.observation.digest,
        }


def read_papers(index: SiteIndex, retrieved_at: str) -> tuple[tuple[Paper, ...], list[Review]]:
    """One statement per annotation, dated by the caller, and what a person must settle."""
    papers, review = [], []
    for page in index.collection("papers"):
        data = index.read(page.path)
        front = front_matter(data.decode("utf-8"))
        if front is None:
            continue
        values = {key: node.text() or "" for key, node in front.mapping().items()}
        lines = {key: f"line {node.line}" for key, node in front.mapping().items()}
        address = values.get("paper_url", "")
        copies, named, others = [], [], []
        for key in ("paper_url", "pdf_url"):
            if not values.get(key):
                continue
            if (urlsplit(values[key]).hostname or "").lower() in OWN_HOSTS:
                review.append(Review(R.BIBLIOGRAPHY_LOCAL_ADDRESS.value, page.path, key))
                continue
            found = from_url(values[key])
            others.append((found, lines[key]))
            media = "application/pdf" if key == "pdf_url" else "unspecified"
            copies.append((found, Copy(values[key], media, "unknown", None, lines[key])))
        try:
            for key, scheme in (("doi", "doi:"), ("arxiv", "arxiv:")):
                if values.get(key):
                    named.append((parse(scheme + values[key]), lines[key]))
        except OcError as error:
            review.append(Review(str(error.code), page.path, "doi or arxiv"))
        known = named + [(i, at) for i, at in others if i.scheme != "url"] or others
        if not known:
            review.append(Review(R.BIBLIOGRAPHY_IDENTIFIER_MISSING.value, page.path))
            continue
        own: Identifier = known[0][0]
        links = [Link("same_work", i, at) for i, at in named[1:]]
        stated_ids = {own.base, *(link.target.base for link in links)}
        links += [Link("grouped_with", i, at) for i, at in others
                  if i.scheme != "url" and i.base not in stated_ids]  # fmt: skip
        authors = strings(front.get("paper_authors"))
        stated = [Stated("authors", authors, lines["paper_authors"])] if authors else []
        stated += [Stated(name, values[key], lines[key])
                   for name, key in (("title", "title"), ("venue", "venue"), ("date", "year"))
                   if values.get(key)]  # fmt: skip
        record = Record(own, "unknown", tuple(stated),
                        tuple(c for i, c in copies if i.scheme == "url" or i.base == own.base),
                        tuple(links))  # fmt: skip
        seen = Observation(record, "site", digest_bytes(data), retrieved_at)
        papers.append(Paper(page.path, page.url, address, seen))
    return tuple(papers), sorted(set(review))
