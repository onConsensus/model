"""Group records into works and versions without choosing between them.

A work joins versions only through a shared identifier or an explicit statement
that they are one work. Similar titles, and groups another service computed,
go to a person. Conflicting values are all kept with the response behind each.
"""

from __future__ import annotations

import datetime as dt
import re
import unicodedata
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from oc.bibliography.adapters import Copy, Link, Record, read_response
from oc.bibliography.identifiers import Identifier, normal_url, parse
from oc.bibliography.providers import providers
from oc.bibliography.reasons import BibliographyReason as R
from oc.core.canonical import digest_object, load_file
from oc.core.contracts import SourceRef, check_version, parse_time
from oc.core.errors import OcError
from oc.core.interfaces import Action, RightsDecision, RightsEvaluator, RightsResult
from oc.core.paths import read_verified
from oc.core.schema import validate

JOINS = frozenset({"same_work", "replaces", "replaced_by"})
# What a reader of the target must know. The reverse form is stated by the target itself.
_NOTICE = {
    "corrects": "corrected_by", "retracts": "retracted_by", "questions": "questioned_by",
    "obsoletes": "obsoleted_by", "updates": "updated_by", "replaces": "replaced_by",
}  # fmt: skip
_OWN_NOTICE = frozenset({"obsoleted_by", "updated_by", "replaced_by", "reported_retracted"})
_COMPARED = ("title", "authors", "venue", "date", "pages", "status")


@dataclass(frozen=True, slots=True)
class Observation:
    record: Record
    provider: str
    digest: str
    retrieved_at: str

    @property
    def source(self) -> dict[str, str]:
        return {"provider": self.provider, "digest": self.digest,
                "retrieved_at": self.retrieved_at}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Holding:
    """A copy someone was allowed to keep, tied to one version and one digest."""

    version: str
    url: str
    retrieved_at: str
    source: SourceRef


@dataclass(slots=True)
class Version:
    """`key` is its identifier. A copy with other text than its record gets `key#content`."""

    key: str
    identity: Identifier
    work: str = ""
    seen: list[Observation] = field(default_factory=list)
    older: list[Observation] = field(default_factory=list)
    copies: list[tuple[Copy, Observation]] = field(default_factory=list)
    notices: list[tuple[str, str, Observation]] = field(default_factory=list)
    content: str = ""

    @property
    def kinds(self) -> list[str]:
        if self.content:
            return ["accepted_manuscript" if self.content == "accepted" else "preprint"]
        return sorted({o.record.kind for o in self.seen} - {"unknown"}) or ["unknown"]

    def stated(self, name: str) -> list[tuple[str | tuple[str, ...], Observation, str]]:
        return [(s.value, o, s.pointer) for o in self.seen for s in o.record.stated
                if s.name == name]  # fmt: skip


@dataclass(frozen=True, slots=True, order=True)
class Review:
    """One question for a person."""

    code: str
    subject: str
    detail: str = ""

    def to_dict(self) -> dict[str, str]:
        return {"code": self.code, "subject": self.subject, "detail": self.detail}


def fold(text: str) -> str:
    """Letters and digits only, without case or accents."""
    text = unicodedata.normalize("NFKD", text).casefold()
    return " ".join(
        re.findall(r"[^\W_]+", "".join(c for c in text if not unicodedata.combining(c)))
    )


def surname(name: str) -> str:
    words = [w for w in fold(name).split() if w not in ("jr", "sr", "ii", "iii", "ed")]
    return words[-1] if words else ""


def _compared(name: str, value: str | tuple[str, ...], aliases: Mapping[str, str]) -> Any:
    if name == "authors":
        return tuple(surname(a) for a in value)
    text = str(value)
    if name == "date":  # providers differ in the day; only another year is a conflict
        return text[:4]
    if name == "pages":
        return tuple(re.findall(r"\w+", text))
    return aliases.get(fold(text), fold(text)) if name == "venue" else fold(text)


class Library:
    def __init__(
        self,
        observations: Iterable[Observation],
        as_of: str,
        *,
        venue_aliases: Sequence[Sequence[str]] = (),
        holdings: Iterable[Holding] = (),
    ) -> None:
        self.as_of = as_of
        self._now = parse_time(as_of)
        self._aliases = {fold(name): fold(names[0]) for names in venue_aliases for name in names}
        self.versions: dict[str, Version] = {}
        self.links: list[tuple[str, Link, Observation]] = []
        self.review: set[Review] = set()
        known = sorted(
            {o for o in observations if o.retrieved_at <= as_of},
            key=lambda o: (o.record.identity.order, o.provider, o.retrieved_at, o.digest),
        )
        newest = {(o.provider, o.record.identity): o for o in known}
        for item in known:
            version = self._version(item.record.identity)
            current = newest[item.provider, item.record.identity] is item
            (version.seen if current else version.older).append(item)
        for version in list(self.versions.values()):
            for item in version.seen:
                self._add_copies(version, item)
                self.links += [(version.key, link, item) for link in item.record.links]
        self._join()
        self._notices()
        self.holdings = {h.version: h for h in holdings if h.retrieved_at <= as_of}
        if missing := set(self.holdings) - set(self.versions):
            raise OcError(R.BIBLIOGRAPHY_ANNOTATION_UNSUPPORTED, "a holding has no version",
                          where=min(missing))  # fmt: skip
        self._check()

    def _version(self, identity: Identifier, content: str = "") -> Version:
        key = str(identity) + (f"#{content}" if content else "")
        if key not in self.versions:
            self.versions[key] = Version(key, identity, content=content)
        return self.versions[key]

    def _add_copies(self, version: Version, item: Observation) -> None:
        preprint = "preprint" in " ".join(version.kinds)
        for copy in item.record.copies:
            other = copy.content if copy.content in ("accepted", "submitted") else ""
            holder = self._version(version.identity, other) if other and not preprint else version
            holder.copies.append((copy, item))

    # Works.

    def _join(self) -> None:
        parent: dict[str, str] = {}

        def root(name: str) -> str:
            while parent.setdefault(name, name) != name:
                name = parent[name]
            return name

        bases = {str(v.identity.base): v.identity.base for v in self.versions.values()}
        for key, link, _ in self.links:
            mine, target = str(self.versions[key].identity.base), str(link.target.base)
            if link.relation not in JOINS or mine == target:
                continue
            if target not in bases:
                self._ask(R.BIBLIOGRAPHY_RECORD_MISSING, str(link.target), f"named by {key}")
                continue
            ours, theirs = self._people(mine), self._people(target)
            if ours and theirs and not ours & theirs:
                self._ask(R.BIBLIOGRAPHY_LINK_CONFLICT, key, f"no shared author with {target}")
                continue
            parent[root(target)] = root(mine)
        groups: dict[str, list[Identifier]] = defaultdict(list)
        for name, base in bases.items():
            groups[root(name)].append(base)
        names = {top: str(min(members, key=lambda i: i.order)) for top, members in groups.items()}
        for version in self.versions.values():
            version.work = names[root(str(version.identity.base))]
        directions = {(k, str(x.target)) for k, x, _ in self.links if x.relation == "replaces"}
        directions |= {(str(x.target), k) for k, x, _ in self.links if x.relation == "replaced_by"}
        for one, other in directions:
            if (other, one) in directions:
                self._ask(R.BIBLIOGRAPHY_LINK_CONFLICT, one, f"replaces and replaced by {other}")
        for key, link, _ in self.links:
            target = str(link.target.base)
            if link.relation == "grouped_with" and (
                target not in bases or self.versions[key].work != names[root(target)]
            ):
                self._ask(R.BIBLIOGRAPHY_LINK_UNCONFIRMED, key, f"grouped with {target}")

    def _people(self, base: str) -> set[str]:
        return {surname(a) for v in self.versions.values() if str(v.identity.base) == base
                for value, _, _ in v.stated("authors") for a in value}  # fmt: skip

    def _notices(self) -> None:
        for key, link, item in self.links:
            if link.relation in _OWN_NOTICE:
                self.versions[key].notices.append((link.relation, str(link.target), item))
            if (seen := _NOTICE.get(link.relation)) and str(link.target) in self.versions:
                self.versions[str(link.target)].notices.append((seen, key, item))

    # Questions for a person.

    def _ask(self, code: R, subject: str, detail: str = "") -> None:
        self.review.add(Review(code.value, subject, detail))

    def conflicts(self, version: Version, name: str) -> bool:
        return len({_compared(name, value, self._aliases)
                    for value, _, _ in version.stated(name)}) > 1  # fmt: skip

    def _check(self) -> None:
        titles: dict[str, set[str]] = defaultdict(set)
        for version in self.versions.values():
            for name in _COMPARED:
                if self.conflicts(version, name):
                    venue = name == "venue"
                    code = R.BIBLIOGRAPHY_VENUE_CONFLICT if venue else R.BIBLIOGRAPHY_FIELD_CONFLICT
                    self._ask(code, version.key, name)
            if len(version.kinds) > 1:
                self._ask(R.BIBLIOGRAPHY_KIND_CONFLICT, version.key, ", ".join(version.kinds))
            for url, licences in self._licences(version).items():
                if len(licences) > 1:
                    self._ask(R.BIBLIOGRAPHY_LICENCE_CONFLICT, version.key, url)
            for relation, by, _ in version.notices:
                self._ask(R.BIBLIOGRAPHY_NOTICE, version.key, f"{relation} {by}")
            if not version.content and not self.has_abstract(version):
                self._ask(R.BIBLIOGRAPHY_ABSTRACT_MISSING, version.key)
            if version.identity.scheme in ("url", "openalex", "dblp") and not version.content:
                self._ask(R.BIBLIOGRAPHY_IDENTIFIER_MISSING, version.key)
            for item in version.seen:
                limit = providers().get(item.provider, {}).get("max_age_days")
                age = self._now - parse_time(item.retrieved_at)
                if limit is not None and age > dt.timedelta(days=limit):
                    self._ask(R.BIBLIOGRAPHY_RECORD_OLD, version.key, item.provider)
            for value, _, _ in version.stated("title"):
                titles[fold(str(value))].add(version.key)
        for keys in titles.values():
            works = {self.versions[k].work: self._work_people(self.versions[k].work) for k in keys}
            for work, people in works.items():
                for other in works:
                    if work < other and people & works[other]:
                        self._ask(R.BIBLIOGRAPHY_POSSIBLE_DUPLICATE, work, f"same title as {other}")

    def _work_people(self, work: str) -> set[str]:
        bases = {str(v.identity.base) for v in self.versions.values() if v.work == work}
        return set().union(*(self._people(base) for base in bases))

    @staticmethod
    def _licences(version: Version) -> dict[str, set[str]]:
        found: dict[str, set[str]] = defaultdict(set)
        for copy, _ in version.copies:
            if copy.licence:
                found[normal_url(copy.url)].add(copy.licence)
        return found

    @staticmethod
    def has_abstract(version: Version) -> bool:
        return any(o.record.abstract for o in version.seen)

    # Use by other areas.

    def find(self, identifier: str | Identifier) -> tuple[Version, ...]:
        """The exact version, or every version when the identifier names no revision."""
        wanted = parse(identifier) if isinstance(identifier, str) else identifier
        exact = [v for v in self.versions.values() if v.identity == wanted]
        if wanted.version is not None or wanted.scheme == "url":
            return tuple(exact)
        return tuple(v for v in self.versions.values() if v.identity.base == wanted)

    def work(self, key: str) -> tuple[Version, ...]:
        return tuple(v for v in self.versions.values() if v.work == key)

    def permission(
        self, version: str, action: Action, evaluator: RightsEvaluator, audience: str, policy: str
    ) -> RightsDecision:
        """Ask the rights area about the held copy. Without one the answer is UNKNOWN."""
        holding = self.holdings.get(version)
        if holding is None:
            body = {"action": action.value, "policy": policy, "version": version}
            return RightsDecision(
                RightsResult.UNKNOWN, policy, digest_object("bibliography.no_copy", body)
            )
        return evaluator.evaluate(holding.source, None, action, audience, self.as_of, policy)

    # Output.

    def _describe(self, version: Version) -> dict[str, Any]:
        fields = {}
        for name in dict.fromkeys(s.name for o in version.seen for s in o.record.stated):
            values: dict[Any, list[dict[str, str]]] = defaultdict(list)
            for value, item, pointer in version.stated(name):
                values[value].append({**item.source, "pointer": pointer})
            fields[name] = {
                "state": "conflict" if self.conflicts(version, name) else "agreed"
                if sum(map(len, values.values())) > 1 else "single",
                "values": [{"value": list(v) if isinstance(v, tuple) else v, "sources": where}
                           for v, where in values.items()],
            }  # fmt: skip
        review = [{**o.source, "pointer": o.record.peer_review}
                  for o in version.seen if o.record.peer_review]  # fmt: skip
        copies: dict[str, list[tuple[Copy, Observation]]] = defaultdict(list)
        for copy, item in version.copies:
            copies[normal_url(copy.url)].append((copy, item))
        held = self.holdings.get(version.key)
        return {
            "version": version.key,
            "kind": version.kinds[0] if len(version.kinds) == 1 else "conflict",
            "fields": fields,
            "abstract": "not_recorded" if version.content else
                        "present" if self.has_abstract(version) else "missing",
            "peer_review": {"state": "stated" if review else "unknown", "sources": review},
            "copies": [
                {"url": url,
                 "media_types": sorted({c.media_type for c, _ in items}),
                 "contents": sorted({c.content for c, _ in items}),
                 "licences": sorted({c.licence for c, _ in items if c.licence}),
                 "sources": [{**o.source, "pointer": c.pointer} for c, o in items]}
                for url, items in copies.items()
            ],
            "held": None if held is None else
                    {"digest": held.source.digest, "retrieved_at": held.retrieved_at,
                     "url": held.url},
            "notices": [{"relation": r, "by": by, **o.source} for r, by, o in version.notices],
            "earlier_responses": [o.source for o in version.older],
        }  # fmt: skip

    def to_dict(self) -> dict[str, Any]:
        works: dict[str, list[Version]] = defaultdict(list)
        for version in self.versions.values():
            works[version.work].append(version)
        result = {
            "schema_version": "1.0",
            "as_of": self.as_of,
            "works": [
                {"work": name, "versions": [
                    self._describe(v)
                    for v in sorted(items, key=lambda v: (v.identity.order, v.content))]}
                for name, items in sorted(works.items())
            ],
            "links": [{"version": key, "relation": link.relation, "target": str(link.target),
                       **item.source, "pointer": link.pointer} for key, link, item in self.links],
            "review": [r.to_dict() for r in sorted(self.review)],
        }  # fmt: skip
        validate(result, "v1/bibliography/library.schema.json")
        return result

    @property
    def digest(self) -> str:
        return digest_object("bibliography.library", self.to_dict())


def load_library(folder: Path, as_of: str, extra: Iterable[Observation] = ()) -> Library:
    """Read `captures.json` and the stored responses it lists, each checked by digest."""
    document = load_file(folder / "captures.json")
    check_version(document)
    validate(document, "v1/bibliography/captures.schema.json")
    found = list(extra)
    for item in document["captures"]:
        parse_time(item["retrieved_at"])
        data = read_verified(folder, item["path"], item["digest"])
        found += [Observation(record, item["provider"], item["digest"], item["retrieved_at"])
                  for record in read_response(item["provider"], data)]  # fmt: skip
    holdings = [Holding(h["version"], h["url"], h["retrieved_at"], SourceRef.from_dict(h["source"]))
                for h in document["holdings"]]  # fmt: skip
    return Library(found, as_of, venue_aliases=document["venue_aliases"], holdings=holdings)
