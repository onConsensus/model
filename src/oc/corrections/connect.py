"""Connections to the claims (#7), retrieval (#14) and index (#4) areas."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import Any, Protocol

from oc.core.canonical import digest_bytes
from oc.core.contracts import parse_time
from oc.core.errors import OcError
from oc.core.interfaces import ClaimStore, ClaimView
from oc.corrections.reasons import CorrectionsReason as R
from oc.corrections.state import Timeline
from oc.editorial.checks import Draft
from oc.index.site import SiteIndex


class CorrectedClaims:
    """A `ClaimStore` that never calls a claim active after its basis has changed."""

    def __init__(
        self,
        claims: ClaimStore,
        timeline: Timeline,
        known_at: str,
        *,
        version_digest: Callable[[ClaimView, str], str | None] | None = None,
    ) -> None:
        self._claims, self._line, self._known_at = claims, timeline, known_at
        self._version_digest = version_digest

    def claim(self, claim_id: str, as_of: str) -> ClaimView:
        view = self._claims.claim(claim_id, as_of)
        states = self._line.states(as_of, self._known_at)
        mine = {d: states[d] for d, n in self._line.record.nodes.items()
                if n.kind == "claim" and n.name == claim_id}  # fmt: skip
        if self._version_digest is not None:
            exact = self._version_digest(view, as_of)
            mine = {d: state for d, state in mine.items() if d == exact}
        if not mine:
            raise OcError(R.CORRECTIONS_NODE_UNKNOWN, "the dependencies of the claim are unknown")
        if view.state != "active" or all(s.usable for s in mine.values()):
            return view
        doubt = any(s.state == "suspended" for s in mine.values())
        return replace(view, state="disputed" if doubt else "withdrawn")


class Withdrawals(Protocol):
    """The part of the retrieval store that removes a source and all made from it."""

    def withdraw(self, digest: str, reason_code: str, at: str) -> Any: ...


def withdraw_from(store: Withdrawals, timeline: Timeline, as_of: str) -> list[str]:
    """Remove every confirmed withdrawal from a store. Repeating changes nothing.

    A corrected source is left to the operator: the old text still answers for the
    time before the correction.
    """
    gone = sorted(d for d, s in timeline.states(as_of).items() if s.state == "withdrawn")
    for digest in gone:
        store.withdraw(digest, R.CORRECTIONS_WITHDRAWN.value, as_of)
    return gone


_KINDS = {"posts": "article", "papers": "citation", "lists": "reading_list"}


def site_nodes(index: SiteIndex, as_of: str) -> list[dict[str, Any]]:
    """The publication as nodes: articles, annotated papers and reading lists.

    An article relies on the annotations it links. All other links are mentions.
    Owners are not recorded in the publication, so they stay empty.
    """
    pages = {p.path: p for name in _KINDS for p in index.collection(name)}
    contents = {path: index.read(path) for path in pages}
    digests = {path: digest_bytes(content) for path, content in contents.items()}
    nodes = []
    for path, page in sorted(pages.items()):
        links: dict[tuple[str, str, int], None] = {}
        for ref in index.uses(path):
            if ref.target in pages and ref.target != path:
                relies = page.collection == "posts" and pages[ref.target].collection == "papers"
                relation = "relies_on" if relies else "mentions"
                links[digests[ref.target], relation, 0] = None
        until, conflict = Draft(contents[path], path, index).embargo(page.slug)
        held = conflict or (until is not None and parse_time(until) > parse_time(as_of))
        nodes.append({
            "digest": digests[path], "name": path, "kind": _KINDS[page.collection],
            "owner": None, "public": page.visible(as_of) and not held, "archived": False,
            "embargo_until": "9999-12-31T23:59:59Z" if conflict else until,
            "depends_on": [{"digest": d, "relation": r, "span": None} for d, r, _ in links],
        })  # fmt: skip
    return _unique(nodes)


def _unique(nodes: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Two files with the same bytes are one version."""
    return list({n["digest"]: n for n in nodes}.values())
