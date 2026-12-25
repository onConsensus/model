"""Read stored provider responses. Data only: nothing here fetches or follows a link.

Each reader states what the response says and where. It never copies an
abstract, only whether one was present, and never rebuilds one from an index.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any
from xml.etree import ElementTree  # noqa: S405 - entity declarations are refused first

from oc.bibliography.identifiers import Identifier, doi, from_url, parse
from oc.bibliography.reasons import BibliographyReason as R
from oc.core.errors import OcError

MAX_TEXT = 2000


@dataclass(frozen=True, slots=True)
class Stated:
    """One value and the place in the response that states it."""

    name: str
    value: str | tuple[str, ...]
    pointer: str


@dataclass(frozen=True, slots=True)
class Copy:
    """A manifestation: one address where one version can be had.

    `content` is submitted, accepted, published or unknown. `licence` is the
    address the provider gives, or None. It is a statement, not a permission.
    """

    url: str
    media_type: str
    content: str
    licence: str | None
    pointer: str


@dataclass(frozen=True, slots=True)
class Link:
    """`same_work` and `replaces` join versions of one work. Others only relate works."""

    relation: str
    target: Identifier
    pointer: str


@dataclass(frozen=True, slots=True)
class Record:
    """What one response says about one version."""

    identity: Identifier
    kind: str
    stated: tuple[Stated, ...]
    copies: tuple[Copy, ...] = ()
    links: tuple[Link, ...] = ()
    abstract: bool = False
    peer_review: str | None = None  # where the response explicitly describes the review


def _fail(detail: str) -> OcError:
    return OcError(R.BIBLIOGRAPHY_RESPONSE_INVALID, detail)


def _text(value: Any) -> str:
    """Plain text: tags, entities of markup and line breaks removed."""
    if not isinstance(value, str | int) or isinstance(value, bool):
        return ""
    text = re.sub(r"</?[A-Za-z][^<>]{0,200}>", "", str(value))
    text = "".join(c if c.isprintable() else " " for c in text)
    return " ".join(text.split())[:MAX_TEXT]


def _stated(*items: tuple[str, Any, str]) -> tuple[Stated, ...]:
    result = []
    for name, value, pointer in items:
        if isinstance(value, list | tuple):
            clean: str | tuple[str, ...] = tuple(t for v in value if (t := _text(v)))
        else:
            clean = _text(value)
        if clean:
            result.append(Stated(name, clean, pointer))
    return tuple(result)


def _json(data: bytes) -> dict[str, Any]:
    def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError
        return result

    try:
        # Providers send decimal scores. They are kept as text and never used.
        value = json.loads(data.decode("utf-8"), parse_float=str, object_pairs_hook=unique)
    except (ValueError, RecursionError):
        raise _fail("not valid JSON") from None
    if not isinstance(value, dict):
        raise _fail("not an object")
    return value


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _known(text: Any) -> Identifier | None:
    try:
        return parse(str(text)) if text else None
    except OcError:
        return None


def _url(text: Any) -> str | None:
    return text if isinstance(text, str) and re.match(r"https?://\S+$", text) else None


def _date(parts: Any) -> str:
    numbers = _list(parts)[0] if _list(parts) else []
    if not _list(numbers) or not all(isinstance(n, int) for n in numbers):
        return ""
    return "-".join(f"{n:02d}" for n in numbers)


_CROSSREF_KINDS = {
    "posted-content": "preprint", "journal-article": "published",
    "proceedings-article": "published", "book-chapter": "published", "book": "published",
    "monograph": "published", "report": "technical_report", "standard": "standard",
}  # fmt: skip
_CROSSREF_LINKS = {
    "is-preprint-of": "same_work", "has-preprint": "same_work", "is-version-of": "same_work",
    "has-version": "same_work", "is-manuscript-of": "same_work", "has-manuscript": "same_work",
    "replaces": "replaces", "is-replaced-by": "replaced_by",
}  # fmt: skip
_UPDATES = {
    "new_version": "replaces", "new_edition": "replaces", "correction": "corrects",
    "corrigendum": "corrects", "erratum": "corrects", "retraction": "retracts",
    "partial_retraction": "retracts", "withdrawal": "retracts", "removal": "retracts",
    "expression_of_concern": "questions",
}  # fmt: skip
_CONTENT = {"am": "accepted", "vor": "published", "acceptedVersion": "accepted",
            "publishedVersion": "published", "submittedVersion": "submitted"}  # fmt: skip


def _crossref(data: bytes) -> Iterator[Record]:
    body = _dict(_json(data).get("message"))
    identity = doi(str(body.get("DOI", "")))
    links = []
    for name, targets in sorted(_dict(body.get("relation")).items()):
        for i, item in enumerate(_list(targets)):
            target = _known(_dict(item).get("id"))
            if name in _CROSSREF_LINKS and target:
                links.append(
                    Link(_CROSSREF_LINKS[name], target, f"/message/relation/{name}/{i}/id")
                )
    for i, item in enumerate(_list(body.get("update-to"))):
        relation, target = _UPDATES.get(str(item.get("type"))), _known(item.get("DOI"))
        if relation and target:
            links.append(Link(relation, target, f"/message/update-to/{i}"))
    for i, item in enumerate(_list(body.get("reference"))):
        if target := _known(_dict(item).get("DOI")):
            links.append(Link("cites", target, f"/message/reference/{i}/DOI"))
    licences: dict[str, str] = {}
    for item in _list(body.get("license")):
        if address := _url(_dict(item).get("URL")):
            licences.setdefault(str(item.get("content-version")), address)
    copies = [
        Copy(address, str(item.get("content-type", "unspecified")),
             _CONTENT.get(str(item.get("content-version")), "unknown"),
             licences.get(str(item.get("content-version"))), f"/message/link/{i}")
        for i, item in enumerate(_list(body.get("link")))
        if (address := _url(_dict(item).get("URL")))
    ]  # fmt: skip
    review = next(
        (f"/message/assertion/{i}" for i, item in enumerate(_list(body.get("assertion")))
         if "peerreview" in re.sub(r"[^a-z]", "", str(_dict(item).get("group_name")).lower())),
        None,
    )  # fmt: skip
    authors = [f"{_dict(a).get('given', '')} {_dict(a).get('family') or _dict(a).get('name', '')}"
               for a in _list(body.get("author"))]  # fmt: skip
    yield Record(
        identity,
        "later_edition" if any(x.relation == "replaces" for x in links)
        else _CROSSREF_KINDS.get(str(body.get("type")), "unknown"),
        _stated(
            ("title", next(iter(_list(body.get("title"))), None), "/message/title/0"),
            ("authors", authors, "/message/author"),
            ("venue", next(iter(_list(body.get("container-title"))), None),
             "/message/container-title/0"),
            ("date", _date(_dict(body.get("issued")).get("date-parts")), "/message/issued"),
            ("pages", body.get("page"), "/message/page"),
        ),
        tuple(copies), tuple(links), bool(body.get("abstract")), review,
    )  # fmt: skip


def _openalex(data: bytes) -> Iterator[Record]:
    body = _json(data)
    own = _known(body.get("doi")) or parse(f"openalex:{str(body.get('id', '')).split('/')[-1]}")
    links, copies = [], []
    for i, item in enumerate(_list(body.get("locations"))):
        item, pointer = _dict(item), f"/locations/{i}"
        page, pdf = _url(item.get("landing_page_url")), _url(item.get("pdf_url"))
        names = {n.base for u in (page, pdf) if u and (n := from_url(u)).scheme != "url"}
        others = sorted(names - {own.base}, key=lambda n: n.order)
        if others:  # OpenAlex groups locations by its own algorithm
            links += [Link("grouped_with", other, pointer) for other in others]
        elif address := pdf or page:
            copies.append(Copy(address, "application/pdf" if pdf else "text/html",
                               _CONTENT.get(str(item.get("version")), "unknown"),
                               _text(item.get("license")) or None, pointer))  # fmt: skip
    if body.get("is_retracted") is True:
        links.append(Link("reported_retracted", own, "/is_retracted"))
    source = _dict(_dict(body.get("primary_location")).get("source"))
    kind = {"preprint": "preprint", "article": "published", "standard": "standard",
            "report": "technical_report"}.get(str(body.get("type")), "unknown")  # fmt: skip
    yield Record(
        own, kind,
        _stated(
            ("title", body.get("title"), "/title"),
            ("authors", [_dict(_dict(a).get("author")).get("display_name")
                         for a in _list(body.get("authorships"))], "/authorships"),
            ("venue", source.get("display_name"), "/primary_location/source/display_name"),
            ("date", body.get("publication_date"), "/publication_date"),
        ),
        tuple(copies), tuple(links), bool(body.get("abstract_inverted_index")),
    )  # fmt: skip


def _dblp(data: bytes) -> Iterator[Record]:
    hits = _dict(_dict(_json(data).get("result")).get("hits"))
    for i, hit in enumerate(_list(hits.get("hit"))):
        info, at = _dict(_dict(hit).get("info")), f"/result/hits/hit/{i}/info"
        address = _url(info.get("ee"))
        found = _known(info.get("doi")) or (from_url(address) if address else None)
        own = found if found and found.scheme != "url" else parse(f"dblp:{info.get('key', '')}")
        named = _dict(info.get("authors")).get("author")
        authors = [_dict(a).get("text") for a in (named if isinstance(named, list) else [named])]
        kind = {
            "Journal Articles": "published",
            "Conference and Workshop Papers": "published",
            "Informal and Other Publications": "preprint",
        }.get(str(info.get("type")))
        copies = (Copy(address, "unspecified", "unknown", None, at + "/ee"),) if address else ()
        yield Record(
            own, kind or "unknown",
            _stated(
                ("title", str(info.get("title", "")).removesuffix("."), at + "/title"),
                ("authors", [re.sub(r" \d{4}$", "", str(a)) for a in authors if a],
                 at + "/authors"),
                ("venue", info.get("venue"), at + "/venue"),
                ("date", info.get("year"), at + "/year"),
                ("pages", info.get("pages"), at + "/pages"),
            ),
            copies,
        )  # fmt: skip


_ATOM = "{http://www.w3.org/2005/Atom}"
_ARXIV = "{http://arxiv.org/schemas/atom}"


def _arxiv(data: bytes) -> Iterator[Record]:
    if re.search(rb"<!(?:DOCTYPE|ENTITY)", data, re.IGNORECASE):
        raise _fail("document type declarations are not allowed")
    try:
        root = ElementTree.fromstring(data)  # noqa: S314 - see above
    except (ElementTree.ParseError, ValueError):
        raise _fail("not valid XML") from None
    for i, entry in enumerate(root.iter(f"{_ATOM}entry"), 1):
        at = f"/feed/entry[{i}]"
        own = from_url(entry.findtext(f"{_ATOM}id", ""))
        if own.scheme != "arxiv" or own.version is None:
            raise _fail("an arXiv entry does not name its revision")
        links = []
        if target := _known(entry.findtext(f"{_ARXIV}doi")):
            links.append(Link("same_work", target, at + "/arxiv:doi"))
        copies = [
            Copy(address, item.get("type", "unspecified"), "submitted", None, f"{at}/link[{j}]")
            for j, item in enumerate(entry.findall(f"{_ATOM}link"), 1)
            if (address := _url(item.get("href"))) and from_url(address).scheme == "arxiv"
        ]
        yield Record(
            own, "preprint" if own.version == 1 else "revised_preprint",
            _stated(
                ("title", entry.findtext(f"{_ATOM}title"), at + "/title"),
                ("authors", [a.findtext(f"{_ATOM}name") for a in entry.findall(f"{_ATOM}author")],
                 at + "/author"),
                ("date", entry.findtext(f"{_ATOM}updated", "")[:10], at + "/updated"),
                # Written by the author. It names a venue; it does not show a review.
                ("journal_ref", entry.findtext(f"{_ARXIV}journal_ref"), at + "/arxiv:journal_ref"),
            ),
            tuple(copies), tuple(links), bool((entry.findtext(f"{_ATOM}summary") or "").strip()),
        )  # fmt: skip


_MONTHS = "January February March April May June July August September October November December"


def _rfc_editor(data: bytes) -> Iterator[Record]:
    body = _json(data)
    own = parse(str(body.get("doc_id", "")))
    links = [
        Link(relation, target, f"/{name}/{i}")
        for name, relation in (("obsoletes", "obsoletes"), ("obsoleted_by", "obsoleted_by"),
                               ("updates", "updates"), ("updated_by", "updated_by"))
        for i, item in enumerate(_list(body.get(name)))
        if (target := _known(item))
    ]  # fmt: skip
    month, _, year = _text(body.get("pub_date")).rpartition(" ")
    names = _MONTHS.split()
    date = f"{year}-{names.index(month) + 1:02d}" if month in names else year
    page = f"https://www.rfc-editor.org/rfc/rfc{own.value}"
    media = {"HTML": ("html", "text/html"), "ASCII": ("txt", "text/plain"),
             "TEXT": ("txt", "text/plain"), "PDF": ("pdf", "application/pdf"),
             "XML": ("xml", "application/xml")}  # fmt: skip
    copies = [Copy(f"{page}.{media[name][0]}", media[name][1], "published", None, f"/format/{i}")
              for i, name in enumerate(_list(body.get("format"))) if name in media]  # fmt: skip
    yield Record(
        own, "standard",
        _stated(
            ("title", body.get("title"), "/title"),
            ("authors", [re.sub(r", Ed\.$", "", str(a)) for a in _list(body.get("authors"))],
             "/authors"),
            ("date", date, "/pub_date"),
            ("status", body.get("status"), "/status"),
        ),
        tuple(copies), tuple(links), bool(body.get("abstract")),
    )  # fmt: skip


def _eips(data: bytes) -> Iterator[Record]:
    """The preamble of an EIP or ERC. The text below it is not read."""
    text = data.decode("utf-8", "replace").replace("\r\n", "\n")
    match = re.match(r"---\n(.*?)\n---(?:\n|$)", text, re.DOTALL)
    if match is None:
        raise _fail("no preamble")
    found: dict[str, tuple[str, int]] = {}
    for number, line in enumerate(match[1].split("\n"), 2):
        key, _, value = line.partition(":")
        if key in found:
            raise _fail("the preamble repeats a key")
        found[key] = (value.strip(), number)
    value = {key: item[0] for key, item in found.items()}
    links = [Link("requires", target, f"line {found['requires'][1]}")
             for item in value.get("requires", "").split(",")
             if (target := _known(f"EIP-{item.strip()}"))]  # fmt: skip
    authors = [re.sub(r"\s*[(<][^)>]*[)>]", "", a) for a in value.get("author", "").split(",")]
    items = (("title", value.get("title")), ("author", authors), ("created", value.get("created")),
             ("status", value.get("status")))  # fmt: skip
    names = {"author": "authors", "created": "date"}
    yield Record(
        parse(f"EIP-{value.get('eip', '')}"), "standard",
        _stated(*((names.get(k, k), v, f"line {found[k][1]}") for k, v in items if k in found)),
        links=tuple(links), abstract="description" in found,
    )  # fmt: skip


class _Head(HTMLParser):
    """The citation_* tags that publishers write for indexing services."""

    def __init__(self) -> None:
        super().__init__()
        self.found: dict[str, list[str]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        name = (values.get("name") or "").lower()
        if tag == "meta" and name.startswith("citation_"):
            self.found.setdefault(name.removeprefix("citation_"), []).append(
                values.get("content") or ""
            )


def _publisher(data: bytes) -> Iterator[Record]:
    head = _Head()
    head.feed(data.decode("utf-8", "replace"))
    found = head.found

    def first(*names: str) -> tuple[str, str]:
        return next(((found[n][0], f"meta citation_{n}") for n in names if n in found), ("", ""))

    if "doi" not in found:
        raise _fail("the page has no citation_doi")
    kind = "published" if first("journal_title", "conference_title", "inbook_title")[0] else ""
    address = _url(first("pdf_url")[0])
    authors = [" ".join(reversed(a.split(", ", 1))) for a in found.get("author", [])]
    date, where = first("publication_date", "online_date", "date")
    yield Record(
        parse("doi:" + found["doi"][0].removeprefix("doi:")), kind or "unknown",
        _stated(
            ("title", *first("title")),
            ("authors", authors, "meta citation_author"),
            ("venue", *first("journal_title", "conference_title", "inbook_title")),
            ("date", date.replace("/", "-"), where),
        ),
        (Copy(address, "application/pdf", "published", None, "meta citation_pdf_url"),)
        if address else (),
        abstract="abstract" in found,
    )  # fmt: skip


_READERS: dict[str, Callable[[bytes], Iterator[Record]]] = {
    "crossref": _crossref,
    "openalex": _openalex,
    "dblp": _dblp,
    "arxiv": _arxiv,
    "rfc_editor": _rfc_editor,
    "eips": _eips,
    "publisher": _publisher,
}


def read_response(provider: str, data: bytes) -> tuple[Record, ...]:
    """Every record in one stored response. A response that says nothing is refused."""
    try:
        records = tuple(_READERS[provider](data))
    except (AttributeError, TypeError, IndexError, ValueError):
        raise _fail("the response does not have the expected shape") from None
    if not records:
        raise _fail("the response holds no record")
    return records
