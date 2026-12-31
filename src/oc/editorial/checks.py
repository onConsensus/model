"""What a draft shows against the published standards. Nothing is rewritten."""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Any

from oc.citations.article import read_article
from oc.core.canonical import digest_bytes
from oc.core.contracts import Outcome, parse_time
from oc.core.errors import OcError
from oc.editorial.piece import Piece
from oc.editorial.reasons import EditorialReason as R
from oc.engineering.scan import front_matter
from oc.engineering.yamlish import Node, parse, strings
from oc.factcheck.plan import read_plan
from oc.index.site import SiteIndex

_WRITER = r"(?:an?\s+)?(?:AI|language model|Claude|ChatGPT|GPT|Gemini|chatbot|machine)\b"
_GENERATED = re.compile(
    r"\bAI (?:research )?draft\b|\bprepared (?:with|by) AI\b|\bAI prepared this\b|"
    r"\bhuman-written edition\b|\bAI (?:research and )?writing assistance\b|"
    rf"\b(?:this|the) (?:\w+ )?(?:article|draft|piece|prose|text)\b[^.]{{0,60}}?\b"
    rf"(?:written|drafted|generated|composed) by {_WRITER}",
    re.IGNORECASE,
)
_ANONYMOUS = re.compile(
    r"\b(?:an?|some|several|two|three|multiple) (?:\w+ )?(?:person|people|sources?|officials?|"
    r"employees?|insiders?) (?:familiar with|close to|with knowledge of|briefed on)\b",
    re.IGNORECASE,
)
_VAGUE = re.compile(
    r"(?:^|[,;:(\u2014] ?|\b(?:that|but|and|as|while|though|because) )"
    r"(?:sources|experts|critics|observers|analysts|insiders|some|many) "
    r"(?:say|said|argue|argued|believe|claim|claimed|warn|warned|agree|suggest)\b",
    re.IGNORECASE,
)
_EXPLAINED = re.compile(r"\banonym\w+|\bnot authori[sz]ed\b|\bnot to be named\b", re.IGNORECASE)
_LABEL = re.compile(r"\b(?:AI|machine)[- ]generated\b", re.IGNORECASE)
_NAME = re.compile(r"\b[A-Z][a-z]\w+(?: [A-Z]\w+)+|\b[A-Z]{2,6}\b")
_NOT_A_NAME = {"USD", "DAO", "AI", "CEO", "On Consensus"}
_HALF_YEAR = dt.timedelta(days=183)
JUDGED = frozenset({R.EDITORIAL_CONFLICT_POSSIBLE, R.EDITORIAL_QUOTATION_UNCITED})


@dataclass(frozen=True, slots=True)
class Problem:
    """`stage` is the stage that cannot be complete while this stands."""

    stage: str
    outcome: Outcome
    code: R
    where: str
    detail: str = ""
    count: int = 1

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage, "outcome": self.outcome.value, "code": self.code.value,
            "where": self.where, "detail": self.detail, "count": self.count,
            "editor_may_settle": self.code in JUDGED,
        }  # fmt: skip


def _fail(stage: str, code: R, where: str, detail: str = "", count: int = 1) -> Problem:
    return Problem(stage, Outcome.FAIL, code, where, detail, count)


def _open(stage: str, code: R, where: str, detail: str = "", count: int = 1) -> Problem:
    return Problem(stage, Outcome.UNKNOWN, code, where, detail, count)


def data(index: SiteIndex, path: str) -> Mapping[str, Node]:
    try:
        return parse(index.read(path).decode("utf-8")).mapping()
    except OcError:
        return {}


class Draft:
    """The exact bytes under review, next to the snapshot of the publication."""

    def __init__(self, content: bytes, path: str, index: SiteIndex) -> None:
        self.digest, self.path, self.index = digest_bytes(content), path, index
        self.content = content
        self.text = content.decode("utf-8").replace("\r\n", "\n")
        self.front = front_matter(self.text) or Node({}, 1)

    def field(self, name: str) -> str | None:
        node = self.front.get(name)
        return node.text() if node else None

    def line(self, offset: int) -> str:
        return f"{self.path}:{self.text.count(chr(10), 0, offset) + 1}"

    def embargo(self, slug: str) -> tuple[str | None, bool]:
        """The latest date known, and whether the two records disagree."""
        path = "_data/embargoes.yml"
        entry = None
        if path in self.index.tree.files or path in self.index.tree.problems:
            try:
                register = parse(self.index.read(path).decode("utf-8"))
            except (OcError, UnicodeDecodeError, RecursionError):
                return None, True
            if not isinstance(register.value, dict):
                return None, True
            entry = register.get(slug)
            if entry is not None and (not entry.mapping() or not entry.get("embargo_until")):
                return None, True
        node = entry.get("embargo_until") if entry else None
        own, listed = self.field("embargo_until"), node.text() if node else None
        if (node and not listed) or (self.front.get("embargo_until") and not own):
            return None, True
        times = [t for t in (own, listed) if t]
        block = self.field("embargo_block") or ""
        if (
            self.front.get("embargo_block")
            and block.lower() not in ("false", "no", "0")
            and not times
        ):
            return None, True
        try:
            latest = max(times, key=parse_time) if times else None
            differs = len(times) == 2 and parse_time(times[0]) != parse_time(times[1])
        except OcError:
            return None, True
        return latest, differs


def authorship(draft: Draft, piece: Piece) -> Iterator[Problem]:
    author, stage = draft.front.get("author"), "draft"
    slug = author.text() if author else None
    known = {p.slug: p for p in draft.index.collection("authors")}
    where = f"{draft.path}:{author.line if author else 1}"
    if slug is None or slug not in known:
        yield _fail(stage, R.EDITORIAL_BYLINE_AMBIGUOUS, where, "one known author is needed")
    elif slug not in piece.slugs("author"):
        yield _open(stage, R.EDITORIAL_AUTHOR_UNRECORDED, where, slug)
    for page in draft.index.collection("posts"):
        if page.slug == piece.slug:
            before = draft.index.value(page.path, "author")[0]
            if before and before != slug:
                yield _fail(stage, R.EDITORIAL_AUTHOR_CHANGED, page.path, before)
    text = [c for c in piece.contributions if c["kind"] in ("text", "analysis")]
    if not any(c["origin"] == "human" and c["kind"] == "text"
               and piece.person(c["identity_ref"]) for c in text):  # fmt: skip
        yield _open(stage, R.EDITORIAL_ORIGIN_UNRECORDED, draft.path, "who wrote the text?")
    for item in text:
        kind = piece.identity_kind(item["identity_ref"])
        if item["origin"] != "human" or kind == "machine":
            yield _fail(stage, R.EDITORIAL_GENERATED_TEXT, "contributions", item["kind"])
        elif kind != "human":
            yield _open(stage, R.EDITORIAL_ORIGIN_UNRECORDED, "contributions", item["kind"])
    for match in _GENERATED.finditer(draft.text):
        yield _fail(stage, R.EDITORIAL_GENERATED_TEXT, draft.line(match.start()),
                    "the draft says so")  # fmt: skip
    for sentence in read_article(draft.content).sentences:
        where = f"{draft.path}:{sentence.start_line}"
        cited = sentence.notes or "](" in sentence.source
        if _ANONYMOUS.search(sentence.text) and not _EXPLAINED.search(sentence.text):
            yield _fail(stage, R.EDITORIAL_ATTRIBUTION_AMBIGUOUS, where, "anonymity unexplained")
        elif _VAGUE.search(sentence.text) and not cited:
            yield _fail(stage, R.EDITORIAL_ATTRIBUTION_AMBIGUOUS, where, "who says so?")


def evidence(draft: Draft, piece: Piece, dossier: Any, queue: Any) -> Iterator[Problem]:
    """Findings of the citation and fact-check areas, if they are about this exact draft."""
    stage = "fact_check"
    if any(c["kind"] == "quotation" and c["origin"] != "human" for c in piece.contributions):
        yield _fail("draft", R.EDITORIAL_QUOTATION_GENERATED, "contributions")
    if not dossier or dossier.get("article") != draft.digest or not piece.past(dossier["as_of"]):
        detail = "about another version" if dossier else ""
        yield _open(stage, R.EDITORIAL_DOSSIER_MISSING, "citations", detail)
    else:
        checks = [c for item in dossier["citations"] for c in item["checks"]]
        checks += dossier["problems"]
        found: Counter[tuple[str, Outcome, R]] = Counter()
        for check in checks:
            if check["code"] == "CITATIONS_QUOTE_IS_INTERPRETATION":
                found["draft", Outcome.FAIL, R.EDITORIAL_QUOTATION_GENERATED] += 1
            elif check["code"] == "CITATIONS_QUOTE_UNCITED":
                found["editorial_review", Outcome.UNKNOWN, R.EDITORIAL_QUOTATION_UNCITED] += 1
            elif check["outcome"] == "FAIL":
                quoted = check["check"] == "quotation"
                code = R.EDITORIAL_QUOTATION_UNVERIFIED if quoted else R.EDITORIAL_CITATION_PROBLEM
                found["draft" if quoted else stage, Outcome.FAIL, code] += 1
            elif check["outcome"] == "UNKNOWN":
                quoted = check["check"] == "quotation"
                code = R.EDITORIAL_QUOTATION_UNVERIFIED if quoted else R.EDITORIAL_CITATION_PROBLEM
                found["draft" if quoted else stage, Outcome.UNKNOWN, code] += 1
        for (where, outcome, code), count in sorted(found.items()):
            yield Problem(where, outcome, code, "citations", count=count)
    if queue is not None and queue.get("article") != draft.digest:
        yield _open(stage, R.EDITORIAL_FACT_PROBLEM, "factcheck", "about another version")
    elif queue is not None:
        failed = [q for q in queue["queue"] if q["outcome"] == "FAIL"]
        if failed:
            yield _fail(stage, R.EDITORIAL_FACT_PROBLEM, "factcheck", count=len(failed))
        open_items = [q for q in queue["queue"] if q["outcome"] == "UNKNOWN"]
        if open_items and not failed:
            yield _open(stage, R.EDITORIAL_FACT_PROBLEM, "factcheck", count=len(open_items))


def interests(draft: Draft, piece: Piece) -> Iterator[Problem]:
    stage = "editorial_review"
    people = sorted({draft.field("author") or "", *piece.slugs("author"), *piece.slugs("editor")})
    pages = {p.slug: p for p in draft.index.collection("authors")}
    now = parse_time(piece.as_of)
    for slug in people:
        if slug not in pages:
            continue
        path = pages[slug].path
        front = front_matter(draft.index.read(path).decode("utf-8")) or Node({}, 1)
        record = front.get("disclosures")
        if record is None or not record.mapping():
            yield _open(stage, R.EDITORIAL_DISCLOSURES_MISSING, path)
            continue
        reviewed = piece.disclosures.get(slug)
        if reviewed is None or now - parse_time(reviewed) > _HALF_YEAR:
            yield _open(stage, R.EDITORIAL_DISCLOSURES_OUTDATED, path, reviewed or "")
        lines = [(node.line, text) for node in record.mapping().values() for text in strings(node)]
        names = {n: line for line, text in lines for n in _NAME.findall(text)}
        for name, line in sorted(names.items()):
            if name not in _NOT_A_NAME and re.search(rf"\b{re.escape(name)}\b", draft.text):
                yield _open(stage, R.EDITORIAL_CONFLICT_POSSIBLE, f"{path}:{line}", name)


def images(draft: Draft, piece: Piece) -> Iterator[Problem]:
    stage = "editorial_review"
    found: dict[str, list[str]] = {}
    if own := draft.field("featured_image"):
        found.setdefault(own.lstrip("/"), []).append(draft.field("featured_caption") or "")
    if entry := data(draft.index, "_data/article_images.yml").get(piece.slug):
        values = {k: n.text() or "" for k, n in entry.mapping().items()}
        found.setdefault(values.get("src", "").lstrip("/"), []).append(values.get("caption", ""))
    for item in read_plan(draft.content):
        if item.kind in ("figure", "caption"):
            words = [item.text] if item.kind == "caption" else []
            found.setdefault(item.name, []).extend(words)
    for path, captions in sorted(found.items()):
        origin = piece.illustrations.get(path)
        labelled = bool(captions) and all(_LABEL.search(c) for c in captions)
        if origin == "machine" and not labelled:
            yield _fail(stage, R.EDITORIAL_IMAGE_UNLABELLED, path)
        elif origin is None and not labelled:
            yield _open(stage, R.EDITORIAL_IMAGE_ORIGIN_UNRECORDED, path)


def embargo(draft: Draft, piece: Piece) -> Iterator[Problem]:
    until, conflict = draft.embargo(piece.slug)
    if conflict:
        yield _open("release", R.EDITORIAL_EMBARGO_CONFLICT, draft.path)
    if until is not None and parse_time(until) > parse_time(piece.as_of):
        yield _open("release", R.EDITORIAL_EMBARGO_ACTIVE, draft.path)
    for seen in piece.observations:
        if (
            seen["public"]
            and seen["subject_digest"] == draft.digest
            and (conflict or (until is not None and parse_time(seen["at"]) < parse_time(until)))
        ):
            stage = "publication_pr" if seen["kind"] == "pull_request" else "release"
            if conflict:
                yield _open(stage, R.EDITORIAL_EMBARGO_CONFLICT, seen["kind"])
            else:
                yield _fail(stage, R.EDITORIAL_EMBARGOED_PREVIEW, seen["kind"])


def check(draft: Draft, piece: Piece, dossier: Any = None, queue: Any = None) -> list[Problem]:
    return [
        *authorship(draft, piece), *evidence(draft, piece, dossier, queue),
        *interests(draft, piece), *images(draft, piece), *embargo(draft, piece),
    ]  # fmt: skip
