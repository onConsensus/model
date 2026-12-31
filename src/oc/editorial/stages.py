"""Twelve stages, each complete only by its own evidence.

A finished stage never completes another one: green checks are not a review, a
review is not the author's decision, and an approval is not a publication.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from oc.core.contracts import Outcome, parse_time
from oc.core.interfaces import ReviewRegistry
from oc.editorial.checks import JUDGED, Problem
from oc.editorial.piece import Piece
from oc.editorial.reasons import EditorialReason as R


@dataclass(frozen=True, slots=True)
class Stage:
    """`about` is what the evidence must name: the brief or the exact draft."""

    name: str
    owner: str
    kind: str
    action: str
    about: str = "draft"
    group: str = ""


STAGES = (
    Stage("brief", "editor", "brief", "Write the brief", "brief", "draft"),
    Stage("dossier", "author", "record", "Collect the sources", "brief", "draft"),
    Stage("outline", "author", "record", "Write the outline", "brief", "draft"),
    Stage("draft", "author", "record", "Finish the draft and record who wrote it", group="draft"),
    Stage("technical_review", "scientific_reviewer", "decision",
          "Ask a scientific reviewer to decide on this draft", group="review"),
    Stage("fact_check", "fact_checker", "record",
          "Ask someone other than the author to check the facts", group="review"),
    Stage("editorial_review", "editor", "decision",
          "Ask a second editor to read this draft end to end", group="review"),
    Stage("author_decision", "author", "record", "Ask the author to decide", group="approval"),
    Stage("publication_pr", "author", "observation", "Open the pull request by hand"),
    Stage("checks", "automation", "observation", "Wait for the checks of this version"),
    Stage("release", "release_owner", "observation", "Leave the release to its owner"),
    Stage("monitoring", "editor", "record", "Plan when to look at it again"),
)  # fmt: skip

_DECISIONS = {
    "technical_review": ("scientific_review", "scientific_reviewer"),
    "editorial_review": ("editorial_acceptance", "editor"),
}
_SEEN = {
    "publication_pr": ("pull_request", ("open", "merged")),
    "checks": ("checks", ("success",)),
    "release": ("publication", ("published",)),
}


@dataclass(frozen=True, slots=True)
class Evidence:
    digest: str
    expires: str | None
    code: R | None


@dataclass(frozen=True, slots=True)
class Result:
    stage: Stage
    state: str
    evidence: tuple[str, ...]
    expires: str | None
    codes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage.name, "state": self.state, "owner": self.stage.owner,
            "evidence": list(self.evidence), "expires": self.expires, "codes": list(self.codes),
            "next_action": None if self.state == "done" else self.stage.action,
        }  # fmt: skip


def _record(stage: Stage, piece: Piece, subject: str | None) -> Iterable[Evidence]:
    authors = piece.authors()
    held = [record for record in piece.records if record["stage"] == stage.name]
    latest: dict[str, dict[str, Any]] = {}
    other = []
    for record in sorted(
        held, key=lambda r: (parse_time(r["at"]), r["outcome"] != "accepted", r["evidence_digest"])
    ):
        person = piece.person(record["identity_ref"])
        if person is not None and record["subject_digest"] == subject:
            latest[person] = record
        else:
            other.append(record)
    for record in (*other, *latest.values()):
        person = piece.person(record["identity_ref"])
        code: R | None = None
        if person is None:
            code = R.EDITORIAL_NOT_A_PERSON
        elif stage.name == "fact_check" and person in authors:
            code = R.EDITORIAL_NOT_INDEPENDENT
        elif stage.owner == "author" and person not in authors:
            code = R.EDITORIAL_WRONG_ROLE
        elif record["subject_digest"] != subject:
            code = R.EDITORIAL_EVIDENCE_STALE
        elif not piece.current(record["expires"]):
            code = R.EDITORIAL_EVIDENCE_EXPIRED
        elif record["outcome"] != "accepted":
            code = R.EDITORIAL_NOT_ACCEPTED
        yield Evidence(record["evidence_digest"], record["expires"], code)


def _decision(
    stage: Stage, piece: Piece, subject: str, reviews: ReviewRegistry
) -> Iterable[Evidence]:
    wanted, role = _DECISIONS[stage.name]
    authors = piece.authors()
    for found in reviews.decisions(subject, piece.as_of):
        code: R | None = None
        person = piece.person(found.identity_ref)
        if found.decision_type == "editorial_sole_owner" and stage.name == "editorial_review":
            code = R.EDITORIAL_SECOND_EDITOR_MISSING
        elif found.decision_type != wanted:
            continue
        elif person is None:
            code = R.EDITORIAL_NOT_A_PERSON
        elif person in authors:
            code = R.EDITORIAL_NOT_INDEPENDENT
        elif found.role != role:
            code = R.EDITORIAL_WRONG_ROLE
        elif found.subject_digest != subject or not piece.past(found.decided_at):
            code = R.EDITORIAL_EVIDENCE_STALE
        elif not piece.current(found.expires):
            code = R.EDITORIAL_EVIDENCE_EXPIRED
        yield Evidence(found.receipt_digest, found.expires, code)
    if piece.decided_elsewhere(wanted, subject):
        yield Evidence("", None, R.EDITORIAL_EVIDENCE_STALE)


def _observation(stage: Stage, piece: Piece, subject: str) -> Iterable[Evidence]:
    """Only the latest observation of this version counts: a run can turn red."""
    kind, good = _SEEN[stage.name]
    seen = sorted((o for o in piece.observations if o["kind"] == kind), key=lambda o: str(o["at"]))
    same = [o for o in seen if o["subject_digest"] == subject]
    for item in same[-1:] or seen[-1:]:
        code: R | None = None
        if item["subject_digest"] != subject:
            code = R.EDITORIAL_EVIDENCE_STALE
        elif item["state"] not in good:
            code = R.EDITORIAL_NOT_ACCEPTED
        elif not piece.current(item["expires"]):
            code = R.EDITORIAL_EVIDENCE_EXPIRED
        yield Evidence(item["evidence_digest"], item["expires"], code)


def assess(
    piece: Piece, digest: str, problems: Sequence[Problem], reviews: ReviewRegistry
) -> list[Result]:
    results = []
    for stage in STAGES:
        subject = piece.brief_digest if stage.about == "brief" else digest
        found: list[Evidence] = []
        if stage.kind == "brief":
            if piece.brief and piece.brief_digest:
                person = piece.person(piece.brief["written_by"])
                code = None if person else R.EDITORIAL_NOT_A_PERSON
                found = [Evidence(piece.brief_digest, None, code)]
        elif stage.kind == "record":
            found = list(_record(stage, piece, subject))
        elif stage.kind == "decision":
            found = list(_decision(stage, piece, digest, reviews))
        else:
            found = list(_observation(stage, piece, digest))
        declined = stage.name in ("author_decision", "fact_check") and any(
            e.code == R.EDITORIAL_NOT_ACCEPTED for e in found
        )
        good = [] if declined else [e for e in found if e.code is None]
        here = [p for p in problems if p.stage == stage.name]
        failed = {p.code.value for p in here if p.outcome is Outcome.FAIL}
        unknown = {p.code.value for p in here if p.outcome is not Outcome.FAIL}
        unknown -= {code.value for code in JUDGED} if good else set()
        # One valid record suffices. Without any, every reason is worth knowing.
        reasons = set() if good else {e.code.value for e in found if e.code}
        if not found:
            reasons = {R.EDITORIAL_EVIDENCE_MISSING.value}
        if failed:
            state = "blocked"
        elif good and not unknown:
            state = "done"
        elif reasons and reasons <= {R.EDITORIAL_EVIDENCE_STALE.value,
                                     R.EDITORIAL_EVIDENCE_EXPIRED.value}:  # fmt: skip
            state = "outdated"
        else:
            state = "open"
        ends = [e.expires for e in good]
        results.append(Result(
            stage, state, tuple(sorted(e.digest for e in good)),
            None if None in ends or not ends else max(str(e) for e in ends),
            tuple(sorted(failed | unknown | reasons)),
        ))  # fmt: skip
    return results
