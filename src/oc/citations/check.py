"""Check each citation in separate steps and build a source dossier.

That a place exists, that a quotation matches and that the source supports the
sentence are three questions. Machines answer the first two. The third is
always for a person and stays pending until a decision is recorded.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from oc.bibliography.identifiers import from_url, normal_url
from oc.bibliography.library import Library, Version, fold, surname
from oc.bibliography.notes import Note
from oc.bibliography.places import find_places
from oc.bibliography.site import OWN_HOSTS
from oc.citations.article import Article, Quote, Reference, Sentence
from oc.citations.reasons import CitationsReason as R
from oc.citations.sources import MAX_EXCERPT, Part, SourceText, normal
from oc.core.canonical import digest_bytes, digest_object
from oc.core.contracts import Outcome
from oc.core.errors import OcError
from oc.core.interfaces import Action, ReviewRegistry, RightsEvaluator, RightsResult
from oc.core.schema import validate

SUPPORT_DECISION = "scientific_review"
_WRONG_VERSION = frozenset({
    R.CITATIONS_VERSION_MISMATCH, R.CITATIONS_OTHER_VERSION_HELD, R.CITATIONS_QUOTE_OTHER_VERSION,
    R.CITATIONS_TEXT_STALE,
})  # fmt: skip
_INACCESSIBLE = frozenset(
    {R.CITATIONS_SOURCE_UNKNOWN, R.CITATIONS_COPY_UNAVAILABLE, "RIGHTS_DENIED", "RIGHTS_UNKNOWN"}
)
_NUMBER = re.compile(r"(?<![\w.,/-])\d+(?:,\d{3})*(?:\.\d+)?(?![\w/])")


@dataclass(frozen=True, slots=True)
class Check:
    """One step. A code is given for every outcome except PASS."""

    check: str
    outcome: Outcome
    code: str | None = None
    detail: str = ""
    line: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"check": self.check, "outcome": self.outcome.value, "code": self.code,
                "detail": self.detail, "line": self.line}  # fmt: skip


def _pass(check: str, detail: str = "", line: int | None = None) -> Check:
    return Check(check, Outcome.PASS, None, detail, line)


def _fail(check: str, code: str, detail: str = "", line: int | None = None) -> Check:
    return Check(check, Outcome.FAIL, str(code), detail, line)


def _unknown(check: str, code: str, detail: str = "", line: int | None = None) -> Check:
    return Check(check, Outcome.UNKNOWN, str(code), detail, line)


def support_subject(sentence: str, version: str | None, source: str | None, places: str) -> str:
    """What a person decides on. Any change to it needs a new decision."""
    return digest_object("citations.support", {
        "places": places, "sentence": normal(sentence), "source": source, "version": version,
    })  # fmt: skip


class Checker:
    def __init__(
        self, library: Library, texts: Mapping[str, SourceText], rights: RightsEvaluator,
        policy_revision: str, *, notes: Iterable[Note] = (), reviews: ReviewRegistry | None = None,
        audience: str = "editor", local_pages: Mapping[str, str] | None = None,
    ) -> None:  # fmt: skip
        """`local_pages` maps an annotation's address to the address of the work itself."""
        self.library, self.texts, self.reviews = library, texts, reviews
        self._rights, self._policy, self._audience = rights, policy_revision, audience
        self._notes = {normal(note.text): note.note_id for note in notes}
        self._local = local_pages or {}
        self._copies = {normal_url(copy.url): v for v in library.versions.values()
                        for copy, _ in v.copies}  # fmt: skip

    # Which source.

    def _identity(self, item: Reference) -> tuple[Check, tuple[Version, ...]]:
        if item.url is None:
            return _unknown("identity", R.CITATIONS_TITLE_ONLY, "no address"), ()
        host = (urlsplit(item.url).hostname or "").lower()
        if not host or host in OWN_HOSTS:
            path = urlsplit(item.url).path
            other = self._local.get(path) or self._local.get(path.rstrip("/") + "/", "")
            if item.names or item.years:  # cited as if our annotation were the work
                return _fail("identity", R.CITATIONS_LOCAL_PERMALINK, other), ()
            return _unknown("identity", R.CITATIONS_LOCAL_REFERENCE, other), ()
        try:
            identifier = from_url(item.url)
        except OcError as error:
            return _unknown("identity", R.CITATIONS_SOURCE_UNKNOWN, str(error.code)), ()
        found = tuple(v for v in self.library.find(identifier) if not v.content)
        if not found and identifier.scheme == "url":
            holder = self._copies.get(identifier.value)
            found = (holder,) if holder else ()
        if not found:
            return _unknown("identity", R.CITATIONS_SOURCE_UNKNOWN, str(identifier)), ()
        label, titles = fold(item.label), self._titles(found)
        if label and titles and not any(label in t or t in label for t in titles):
            others = [v for v in self.library.versions.values() if v.work != found[0].work]
            if label in self._titles(others):
                return _fail("identity", R.CITATIONS_TITLE_OF_ANOTHER, str(identifier)), found
            # "full text" or "section 3" describe a link. Only a title can contradict one.
            if len(label.split()) > 2 and item.label[0].isupper() and not find_places(item.label):
                return _unknown("identity", R.CITATIONS_TITLE_DIFFERS), found
        return _pass("identity", str(identifier)), found

    @staticmethod
    def _titles(versions: Iterable[Version]) -> set[str]:
        return {fold(str(t)) for v in versions for t, _, _ in v.stated("title")}

    def _version(self, item: Reference, found: tuple[Version, ...]) -> tuple[Check, Version | None]:
        named = found[0].identity.version if len(found) == 1 else None
        if item.revision is not None and found and found[0].identity.scheme == "arxiv":
            chosen = [v for v in found if v.identity.version == item.revision]
            if named is not None and named != item.revision:
                return _fail(
                    "version",
                    R.CITATIONS_VERSION_MISMATCH,
                    f"the address names v{named}, the text v{item.revision}",
                ), None
            found = tuple(chosen) or found
        if len(found) > 1:
            names = ", ".join(sorted(v.key for v in found))
            return _unknown("version", R.CITATIONS_VERSION_UNSTATED, names), None
        version = found[0]
        relations = {relation for relation, _, _ in version.notices}
        by = ", ".join(sorted(b for r, b, _ in version.notices))
        if relations & {"retracted_by", "reported_retracted"}:
            return _fail("version", R.CITATIONS_RETRACTED, by), version
        if relations & {"corrected_by", "replaced_by", "questioned_by", "obsoleted_by"}:
            return _unknown("version", R.CITATIONS_CORRECTED, by), version
        return _pass("version", version.key), version

    def _attribution(self, item: Reference, version: Version) -> Iterator[Check]:
        known = {surname(a) for value, _, _ in version.stated("authors") for a in value}
        names = re.sub(r"\b(?:et al\.?|and (?:colleagues|others))", "", item.names)
        stated = {surname(n) for n in re.split(r",|;|\band\b|&", names)} - {""}
        if known and stated and stated - known:
            yield _fail(
                "attribution", R.CITATIONS_AUTHOR_MISMATCH, ", ".join(sorted(stated - known))
            )
        elif known and stated:
            yield _pass("attribution")
        years = {str(value)[:4] for value, _, _ in version.stated("date")}
        if stated and item.years and years:
            if years & set(item.years):
                yield _pass("date")
            else:
                yield _fail("date", R.CITATIONS_DATE_MISMATCH, ", ".join(sorted(years)))

    # What the source says.

    def _text(self, version: Version) -> tuple[SourceText | None, Check]:
        """The text of this exact version, if this audience may read it."""
        held = self.library.holdings.get(version.key)
        if held is None:
            others = [v.key for v in self.library.work(version.work)
                      if v.key != version.key and v.key in self.library.holdings]  # fmt: skip
            if others:
                return None, _unknown("access", R.CITATIONS_OTHER_VERSION_HELD, ", ".join(others))
            return None, _unknown("access", R.CITATIONS_COPY_UNAVAILABLE)
        answer = self._allowed(version.key, Action.RETRIEVE_LOCAL)
        if answer is not RightsResult.ALLOW:
            denied = answer is RightsResult.DENY
            return None, _unknown("access", "RIGHTS_DENIED" if denied else "RIGHTS_UNKNOWN")
        text = self.texts.get(version.key)
        if text is None:
            return None, _unknown("access", R.CITATIONS_COPY_UNAVAILABLE, "no text was extracted")
        if text.digest != held.source.digest:
            return None, _unknown("access", R.CITATIONS_TEXT_STALE)
        return text, _pass("access", text.digest)

    def _allowed(self, version: str, action: Action) -> RightsResult:
        return self.library.permission(
            version, action, self._rights, self._audience, self._policy
        ).result

    def _places(self, item: Reference, version: Version, text: SourceText | None
                ) -> tuple[list[Check], list[Part] | None]:  # fmt: skip
        """`None` for the parts means that no place narrows the search."""
        extent = {normal(str(v)).replace("–", "-") for v, _, _ in version.stated("pages")}
        places = [p for p in item.places
                  if not (p.kind == "page" and f"{p.first}-{p.last}" in extent)]  # fmt: skip
        checks, parts = [], list[Part]()
        if not places and not item.headings:
            return [_unknown("place", R.CITATIONS_PLACE_UNSTATED)], None
        for one in places:
            exists = text.has(one) if text else None
            if text and exists:
                checks.append(_pass("place", str(one)))
                parts += text.at(one)
            elif exists is False:
                checks.append(_fail("place", R.CITATIONS_PLACE_MISSING, str(one)))
            elif text:
                checks.append(_unknown("place", R.CITATIONS_PLACE_NOT_INDEXED, str(one)))
        for heading in item.headings if text else ():
            named = [p for p in text.parts if fold(p.heading) == fold(heading)] if text else []
            if named:
                checks.append(_pass("place", f"heading “{heading}”"))
                parts += named
            else:
                checks.append(_unknown("place", R.CITATIONS_PLACE_NOT_INDEXED, f"“{heading}”"))
        return checks, parts or None

    def _quote(
        self, quote: Quote, version: Version, text: SourceText, parts: list[Part] | None
    ) -> tuple[Check, dict[str, Any] | None]:
        words = quote.text.rstrip(" ,.;") if quote.text[-1:] in ",.;" else quote.text
        if (note := self._notes.get(normal(quote.text)) or self._notes.get(normal(words))) and (
            text.find(words) is None
        ):
            return _fail("quotation", R.CITATIONS_QUOTE_IS_INTERPRETATION, note, quote.line), None
        found = text.find(words, parts)
        if found is None and parts is not None and (found := text.find(words)):
            return (_fail("quotation", R.CITATIONS_QUOTE_ELSEWHERE, str(found.place), quote.line),
                    self._excerpt(found.text, found.digest, str(found.place), version))  # fmt: skip
        if found:
            detail = str(found.place) + (", with omissions" if found.shortened else "")
            return (_pass("quotation", detail, quote.line),
                    self._excerpt(found.text, found.digest, str(found.place), version))  # fmt: skip
        if len(quote.notes) > 1:
            return _unknown("quotation", R.CITATIONS_ATTRIBUTION_AMBIGUOUS,
                            ", ".join(quote.notes), quote.line), None  # fmt: skip
        for other in self.library.work(version.work):
            elsewhere = self.texts.get(other.key)
            if (
                other.key != version.key
                and elsewhere
                and elsewhere.find(words)
                and self._allowed(other.key, Action.RETRIEVE_LOCAL) is RightsResult.ALLOW
            ):
                return _fail(
                    "quotation", R.CITATIONS_QUOTE_OTHER_VERSION, other.key, quote.line
                ), None
        if text.scanned:
            return _unknown("quotation", R.CITATIONS_SCAN_UNCERTAIN, "", quote.line), None
        together, total = text.run(words)
        if together * 2 >= total:
            detail = f"{together} of {total} words stand together in the source"
            return _fail("quotation", R.CITATIONS_QUOTE_PARTIAL, detail, quote.line), None
        return _fail("quotation", R.CITATIONS_QUOTE_DIFFERS, "", quote.line), None

    def _excerpt(self, words: str, digest: str, where: str, version: Version) -> dict[str, Any]:
        """The matched words if they may be passed on, otherwise only where they stand."""
        open_ = self._allowed(version.key, Action.REDISTRIBUTE) is RightsResult.ALLOW
        return {"place": where, "digest": digest,
                "text": words if open_ and len(words) <= MAX_EXCERPT else None}  # fmt: skip

    @staticmethod
    def _values(sentence: Sentence, item: Reference, text: SourceText) -> Iterator[Check]:
        """Numbers of a sentence that cites a table, figure or data field."""
        cited = [p for one in item.places if one.kind in ("table", "figure", "field")
                 for p in text.at(one)]  # fmt: skip
        if not cited:
            return
        here = {n.replace(",", "") for p in cited for n in _NUMBER.findall(p.text)}
        for number in dict.fromkeys(_NUMBER.findall(sentence.text)):
            value = number.replace(",", "")
            if value in here:
                yield _pass("value", number, sentence.start_line)
                continue
            other = [
                str(p.place)
                for p in text.parts
                if p.place.kind == cited[0].place.kind
                and value in {n.replace(",", "") for n in _NUMBER.findall(p.text)}
            ]
            if other:
                yield _fail("value", R.CITATIONS_VALUE_ELSEWHERE, f"{number} is in {other[0]}",
                            sentence.start_line)  # fmt: skip
            else:
                yield _unknown("value", R.CITATIONS_VALUE_NOT_FOUND, number, sentence.start_line)

    # One citation and the whole article.

    def _support(self, sentence: Sentence, version: Version | None, item: Reference
                 ) -> dict[str, Any]:  # fmt: skip
        held = self.library.holdings.get(version.key) if version else None
        subject = support_subject(
            sentence.text, version.key if version else None, held.source.digest if held else None,
            "; ".join(str(p) for p in item.places),
        )  # fmt: skip
        receipts = [] if self.reviews is None or held is None else [
            d.receipt_digest for d in self.reviews.decisions(subject, self.library.as_of)
            if d.decision_type == SUPPORT_DECISION
        ]  # fmt: skip
        return {
            "start_line": sentence.start_line, "end_line": sentence.end_line,
            "sentence_digest": digest_bytes(normal(sentence.text).encode()),
            "subject_digest": subject, "state": "decided" if receipts else "pending",
            "receipts": receipts,
        }  # fmt: skip

    def citation(self, item: Reference, article: Article) -> dict[str, Any]:
        identity, found = self._identity(item)
        checks, excerpts = [identity], []
        version, text = None, None
        uses = article.uses(item.note)
        if found:
            check, version = self._version(item, found)
            checks.append(check)
        if version:
            checks += self._attribution(item, version)
            text, access = self._text(version)
            checks.append(access)
            place_checks, parts = self._places(item, version, text)
            checks += place_checks
            if text:
                for use in uses:
                    for quote in use.quotes:
                        if item.note in quote.notes:
                            check, excerpt = self._quote(quote, version, text, parts)
                            checks.append(check)
                            excerpts += [excerpt] if excerpt else []
                    checks += self._values(use, item, text)
        support = [self._support(use, version, item) for use in uses]
        pending = not support or any(s["state"] == "pending" for s in support)
        return {
            "note": item.note, "number": item.number, "line": item.line, "url": item.url,
            "version": version.key if version else None,
            "source_digest": text.digest if text else None,
            "places": [p.to_dict() for p in item.places],
            "checks": [c.to_dict() for c in checks], "excerpts": excerpts, "support": support,
            "support_code": R.CITATIONS_SUPPORT_PENDING.value if pending else None,
            "outcome": outcome(checks),
        }  # fmt: skip

    def dossier(self, article: Article) -> dict[str, Any]:
        """A `v1/citations/dossier` document."""
        defined = {r.note for r in article.references}
        used = {n for s in article.sentences for n in s.notes}
        problems = [_fail("note", R.CITATIONS_NOTE_REPEATED, note, line)
                    for note, line in article.repeated]  # fmt: skip
        problems += [
            _fail("note", R.CITATIONS_NOTE_MISSING, note, s.start_line)
            for s in article.sentences
            for note in s.notes
            if note not in defined
        ]
        problems += [
            _unknown("note", R.CITATIONS_NOTE_UNUSED, r.note, r.line)
            for r in article.references
            if r.note not in used and r.number == 1
        ]
        problems += [_unknown("quotation", R.CITATIONS_QUOTE_UNCITED, "", q.line)
                     for s in article.sentences for q in s.quotes
                     if not q.notes and len(q.text.split()) > 3]  # fmt: skip
        result = {
            "schema_version": "1.0", "as_of": self.library.as_of, "article": article.digest,
            "library": self.library.digest, "policy_revision": self._policy,
            "citations": [self.citation(item, article) for item in article.references],
            "problems": [p.to_dict() for p in problems],
        }  # fmt: skip
        validate(result, "v1/citations/dossier.schema.json")
        return result


def outcome(checks: Iterable[Check]) -> str:
    """The most serious finding. None of these says that the source supports the sentence."""
    failed = [c for c in checks if c.outcome is Outcome.FAIL]
    open_ = {c.code for c in checks if c.outcome is Outcome.UNKNOWN}
    if any(c.code not in _WRONG_VERSION for c in failed):
        return "mismatch"
    if failed or open_ & _WRONG_VERSION:
        return "wrong_version"
    if open_ & _INACCESSIBLE:
        return "inaccessible"
    return "pending_interpretation" if open_ else "verified_locator"
