"""Assess recorded decisions as they stood at a given time.

A ledger may hold anything a person or tool recorded, including a machine's
claim to have approved something. Nothing in it counts until every check here
passes, and a decision that stops counting stays in the history.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import parse_time
from oc.core.errors import OcError, Reason
from oc.core.interfaces import HumanDecision
from oc.core.schema import validate
from oc.review.log import Entry, LogFormat, append_entry, empty_log, read_log
from oc.review.policy import DECISIONS, Independence, is_clear_consent
from oc.review.reasons import ReviewReason as R

FORMAT = LogFormat("review", "ledger", R.REVIEW_LOG_BROKEN)

# A valid objection still blocks when the person is not independent. These
# faults, in contrast, mean that no person clearly objected.
_VOID = frozenset(
    {
        R.REVIEW_NOT_HUMAN,
        R.REVIEW_BOT_COMMENT,
        R.REVIEW_POSTED_BY_OTHER,
        R.REVIEW_SOURCE_EDITED,
        R.REVIEW_SOURCE_REUSED,
        R.REVIEW_CONSENT_AMBIGUOUS,
        R.REVIEW_ROLE_NOT_PERMITTED,
        R.REVIEW_TIME_INVALID,
        R.REVIEW_SUPERSEDED,
        R.REVIEW_SUBJECT_CHANGED,
    }
)


# Only an attributable human statement can suspend a prior approval. An
# ambiguous but otherwise attributable replacement cannot lift an objection.
_UNATTRIBUTABLE = _VOID - {R.REVIEW_CONSENT_AMBIGUOUS}


@dataclass(frozen=True, slots=True)
class Assessment:
    receipt_digest: str
    receipt: Mapping[str, Any]
    codes: tuple[R, ...]

    @property
    def approves(self) -> bool:
        return not self.codes and self.receipt["outcome"] == "APPROVE"

    @property
    def rejects(self) -> bool:
        return self.receipt["outcome"] == "REJECT" and not _VOID.intersection(self.codes)


@dataclass(frozen=True, slots=True)
class Requirement:
    """The state of one required decision: APPROVED, REJECTED or PENDING."""

    subject_id: str
    subject_digest: str
    decision_type: str
    state: str
    codes: tuple[R, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "subject_id": self.subject_id,
            "subject_digest": self.subject_digest,
            "decision_type": self.decision_type,
            "roles": sorted(DECISIONS[self.decision_type].roles),
            "state": self.state,
            "reason_codes": [code.value for code in self.codes],
        }


def receipt_digest(body: Mapping[str, Any]) -> str:
    return digest_object("review.receipt", dict(body))


def _codes(found: set[R]) -> tuple[R, ...]:
    return tuple(sorted(found))


def _check_instant(as_of: str) -> None:
    if parse_time(as_of).isoformat(timespec="seconds").replace("+00:00", "Z") != as_of:
        raise OcError(Reason.INVALID_TIMESTAMP, "as_of needs a canonical UTC timestamp")


class ReviewLedger:
    """Implements `oc.core.interfaces.ReviewRegistry`."""

    def __init__(self, document: Any, *, expected_head: str | None = None) -> None:
        self._entries = read_log(FORMAT, deepcopy(document))
        if expected_head is not None and expected_head != self.head:
            raise OcError(R.REVIEW_LOG_BROKEN, "the ledger does not match the pinned head")
        self._check_references()
        self._by_kind: dict[str, list[Entry]] = defaultdict(list)
        self._identity_history: dict[str, list[Entry]] = defaultdict(list)
        for entry in self._entries:
            self._by_kind[entry.kind].append(entry)
            if entry.kind == "identity":
                self._identity_history[entry.body["identity_ref"]].append(entry)
        self._history_cache: tuple[str, tuple[Assessment, ...]] | None = None

    @property
    def head(self) -> str | None:
        return self._entries[-1].digest if self._entries else None

    # Reading the log -------------------------------------------------------

    def _of(self, kind: str, as_of: str) -> Iterator[Entry]:
        for entry in self._by_kind.get(kind, ()):
            if entry.at > as_of:
                return
            yield entry

    def _check_references(self) -> None:
        people: dict[str, Mapping[str, Any]] = {}
        controllers: dict[str, str] = {}
        assignments: set[str] = set()
        subjects: dict[str, str] = {}
        receipts: dict[str, Mapping[str, Any]] = {}
        receipt_ids: set[str] = set()
        for entry in self._entries:
            body, where = entry.body, f"/entries/{entry.index}/body"
            if "identity_ref" in body and entry.kind != "identity":
                if body["identity_ref"] not in people:
                    raise OcError(R.REVIEW_REFERENCE_UNKNOWN, "unknown identity", where=where)
            if entry.kind == "identity":
                name, controller = body["identity_ref"], body["controller"]
                known = people.get(name)
                if known and (known["kind"], known["controller"]) != (body["kind"], controller):
                    raise OcError(
                        Reason.DUPLICATE_ID, "an identity cannot become another", where=where
                    )
                person = body if controller == name else people.get(controller)
                if person is None or person["kind"] != "human":
                    raise OcError(
                        R.REVIEW_REFERENCE_UNKNOWN, "the controller is not a person", where=where
                    )
                if body["kind"] != "human" and body["capabilities"]:
                    raise OcError(
                        R.REVIEW_NOT_HUMAN, "only a person can hold a review role", where=where
                    )
                people[name] = body
                controllers[name] = name if name == controller else controllers[controller]
            elif entry.kind == "subject":
                if subjects.setdefault(body["digest"], body["subject_id"]) != body["subject_id"]:
                    raise OcError(Reason.DUPLICATE_ID, "two subjects share one digest", where=where)
            elif entry.kind == "assignment":
                if body["assignment_id"] in assignments:
                    raise OcError(Reason.DUPLICATE_ID, "assignment_id is repeated", where=where)
                assignments.add(body["assignment_id"])
            elif entry.kind == "recusal":
                if body["assignment_id"] not in assignments:
                    raise OcError(R.REVIEW_REFERENCE_UNKNOWN, "unknown assignment", where=where)
            elif entry.kind == "receipt":
                for field in ("decided_at", "expires"):
                    if body[field] is not None:
                        parse_time(body[field], f"{where}/{field}")
                if "posted_at" in body["source"]:
                    parse_time(body["source"]["posted_at"], f"{where}/source/posted_at")
                if body["receipt_id"] in receipt_ids:
                    raise OcError(Reason.DUPLICATE_ID, "receipt_id is repeated", where=where)
                earlier = receipts.get(body["supersedes"]) if body["supersedes"] else None
                if body["supersedes"] and earlier is None:
                    raise OcError(R.REVIEW_REFERENCE_UNKNOWN, "unknown receipt", where=where)
                if earlier is not None and any(
                    earlier[key] != body[key] for key in ("subject_digest", "decision_type")
                ):
                    raise OcError(
                        R.REVIEW_REFERENCE_UNKNOWN, "supersedes another decision", where=where
                    )
                if earlier is not None and (
                    controllers[earlier["identity_ref"]] != controllers[body["identity_ref"]]
                ):
                    raise OcError(
                        R.REVIEW_POSTED_BY_OTHER, "only the decider can supersede", where=where
                    )
                receipt_ids.add(body["receipt_id"])
                receipts[receipt_digest(body)] = body
        self._people = people
        self._controllers = controllers

    def _person(self, identity_ref: str) -> str:
        """The person behind an identity. Two accounts of one person are one reviewer."""
        return self._controllers[identity_ref]

    def _identity_entry(
        self,
        identity_ref: str,
        as_of: str,
        *,
        through: int | None = None,
    ) -> Entry | None:
        found = None
        for entry in self._identity_history.get(identity_ref, ()):
            if entry.at > as_of or (through is not None and entry.index > through):
                break
            found = entry
        return found

    def _identity(self, identity_ref: str, as_of: str) -> Mapping[str, Any] | None:
        entry = self._identity_entry(identity_ref, as_of)
        return entry.body if entry else None

    def _chain(self, identity_ref: str) -> Iterator[str]:
        current = identity_ref
        while current in self._people:
            yield current
            controller = self._people[current]["controller"]
            if current == controller:
                break
            current = controller

    def _roles(self, identity_ref: str, as_of: str, *, through: int | None = None) -> set[str]:
        """Every account in the controller chain must hold the role."""
        roles: set[str] | None = None
        for name in self._chain(identity_ref):
            entry = self._identity_entry(name, as_of, through=through)
            if entry is None or entry.body["kind"] != "human":
                return set()
            stated = set(entry.body["capabilities"])
            roles = stated if roles is None else roles & stated
        return roles or set()

    def _people_with(self, roles: frozenset[str], as_of: str) -> set[str]:
        names = {e.body["identity_ref"] for e in self._of("identity", as_of)}
        found = set()
        for name in names:
            if roles & self._roles(name, as_of):
                found.add(name)
        return found

    # Conflicts -------------------------------------------------------------

    def conflicts(
        self,
        subject_digest: str,
        decision_type: str,
        identity_ref: str,
        as_of: str,
        evidence: Sequence[str] = (),
    ) -> tuple[R, ...]:
        """Why this person cannot independently make this decision."""
        needed = DECISIONS[decision_type].independence
        if needed is Independence.NONE:
            return ()
        if identity_ref not in self._people:
            raise OcError(R.REVIEW_REFERENCE_UNKNOWN, "unknown identity")
        person = self._person(identity_ref)
        found: set[R] = set()
        known_author = False
        for entry in self._of("contribution", as_of):
            if entry.body["subject_digest"] != subject_digest:
                continue
            author = entry.body["part"] == "author"
            known_author |= author
            if self._person(entry.body["identity_ref"]) == person:
                if author:
                    found.add(R.REVIEW_SELF_REVIEW)
                elif needed is Independence.FULL:
                    found.add(R.REVIEW_SHARED_EXECUTION)
            if needed is Independence.FULL and set(evidence) & set(entry.body["evidence"]):
                found.add(R.REVIEW_SHARED_EVIDENCE)
        if not known_author:
            found.add(R.REVIEW_CONTRIBUTORS_UNKNOWN)
        return _codes(found)

    def assignment_conflicts(
        self, subject_digest: str, decision_type: str, identity_ref: str, as_of: str
    ) -> tuple[R, ...]:
        """Why this person cannot be assigned. Empty means they can."""
        _check_instant(as_of)
        found = set(self.conflicts(subject_digest, decision_type, identity_ref, as_of))
        identity = self._identity(identity_ref, as_of)
        if identity is None or identity["kind"] != "human":
            found.add(R.REVIEW_NOT_HUMAN)
        elif not DECISIONS[decision_type].roles & self._roles(identity_ref, as_of):
            found.add(R.REVIEW_ROLE_NOT_PERMITTED)
        for body, recused in self._assignments(subject_digest, as_of):
            if self._person(body["identity_ref"]) != self._person(identity_ref):
                continue
            if recused:
                found.add(R.REVIEW_RECUSED)
            elif body["decision_type"] != decision_type:
                found.add(R.REVIEW_ASSIGNMENT_CONFLICT)
        return _codes(found)

    def _assignments(
        self,
        subject_digest: str,
        as_of: str,
        *,
        through: int | None = None,
    ) -> Iterator[tuple[Mapping[str, Any], bool]]:
        recused = {
            e.body["assignment_id"]
            for e in self._of("recusal", as_of)
            if through is None or e.index <= through
        }
        for entry in self._of("assignment", as_of):
            if through is not None and entry.index > through:
                break
            if entry.body["subject_digest"] == subject_digest:
                yield entry.body, entry.body["assignment_id"] in recused

    # Decisions -------------------------------------------------------------

    def _assess(self, entry: Entry, as_of: str) -> Assessment:
        body = entry.body
        source, kind = body["source"], body["decision_type"]
        rule = DECISIONS[kind]
        name = body["identity_ref"]
        found: set[R] = set()

        decided_at = body["decided_at"]
        declaration = self._identity_entry(name, min(decided_at, entry.at), through=entry.index)
        required = {body["role"]}
        if kind == "editorial_sole_owner":
            required.add("release_owner")
        if declaration is None or declaration.body["kind"] != "human":
            found.add(R.REVIEW_NOT_HUMAN)
        elif required - self._roles(name, min(decided_at, entry.at), through=entry.index):
            found.add(R.REVIEW_ROLE_NOT_PERMITTED)
        elif body["outcome"] == "APPROVE":
            for controller in self._chain(name):
                controller_entry = self._identity_entry(
                    controller, min(decided_at, entry.at), through=entry.index
                )
                if controller_entry is not None and any(
                    change.index > controller_entry.index
                    and change.at <= as_of
                    and required - set(change.body["capabilities"])
                    for change in self._identity_history[controller]
                ):
                    found.add(R.REVIEW_ROLE_REVOKED)
                    break
        if body["role"] not in rule.roles:
            found.add(R.REVIEW_ROLE_NOT_PERMITTED)
        if source["author_type"] != "user":
            found.add(R.REVIEW_BOT_COMMENT)
        if source["posted_by"] != name:
            found.add(R.REVIEW_POSTED_BY_OTHER)
        if source["edited"]:
            found.add(R.REVIEW_SOURCE_EDITED)
        if not is_clear_consent(source["statement"], body["outcome"], kind, body["subject_digest"]):
            found.add(R.REVIEW_CONSENT_AMBIGUOUS)

        found.update(self.conflicts(body["subject_digest"], kind, name, as_of, body["evidence"]))
        if rule.independence is not Independence.NONE and body["conflicts"]:
            found.add(R.REVIEW_DECLARED_CONFLICT)
        if kind == "replication_confirmation" and not body["evidence"]:
            found.add(R.REVIEW_EVIDENCE_MISSING)
        if rule.independence is Independence.FULL:
            found.update(self._assignment_faults(body, decided_at, through=entry.index))
            found.update(self._assignment_faults(body, as_of))
        if kind == "editorial_sole_owner":
            at_decision = self._people_with(rule.roles, decided_at)
            at_query = self._people_with(rule.roles, as_of)
            if {self._person(n) for n in at_decision | at_query} - {self._person(name)}:
                found.add(R.REVIEW_SECOND_EDITOR_EXISTS)

        if (
            decided_at > entry.at
            or source.get("posted_at", decided_at) != decided_at
            or (body["expires"] is not None and body["expires"] <= decided_at)
        ):
            found.add(R.REVIEW_TIME_INVALID)
        if body["expires"] is not None and body["expires"] <= as_of:
            found.add(R.REVIEW_EXPIRED)
        return Assessment(receipt_digest(body), body, _codes(found))

    def _assignment_faults(
        self,
        body: Mapping[str, Any],
        as_of: str,
        *,
        through: int | None = None,
    ) -> set[R]:
        mine = [
            (assignment, recused)
            for assignment, recused in self._assignments(
                body["subject_digest"], as_of, through=through
            )
            if self._person(assignment["identity_ref"]) == self._person(body["identity_ref"])
        ]
        if any(recused for _, recused in mine):
            return {R.REVIEW_RECUSED}
        kinds = {assignment["decision_type"] for assignment, _ in mine}
        if body["decision_type"] not in kinds:
            return {R.REVIEW_NOT_ASSIGNED}
        return {R.REVIEW_ASSIGNMENT_CONFLICT} if len(kinds) > 1 else set()

    def _subject_revisions(self, as_of: str) -> tuple[dict[str, Entry], dict[str, str]]:
        current: dict[str, Entry] = {}
        subjects = {}
        for entry in self._of("subject", as_of):
            name, digest = entry.body["subject_id"], entry.body["digest"]
            subjects[digest] = name
            if name not in current or current[name].body["digest"] != digest:
                current[name] = entry
        return current, subjects

    def _stale(
        self,
        entry: Entry,
        revisions: Mapping[str, Entry],
        subjects: Mapping[str, str],
    ) -> bool:
        digest = entry.body["subject_digest"]
        name = subjects.get(digest)
        current = revisions.get(name) if name is not None else None
        return current is not None and (
            current.body["digest"] != digest
            or entry.index < current.index
            or entry.body["decided_at"] < current.at
        )

    def _history(self, as_of: str) -> tuple[Assessment, ...]:
        cached = self._history_cache
        if cached is not None and cached[0] == as_of:
            return cached[1]
        _check_instant(as_of)
        entries = tuple(self._of("receipt", as_of))
        revisions, subjects = self._subject_revisions(as_of)
        assessments: dict[str, Assessment] = {}
        positions: dict[tuple[str, str, str], list[Assessment]] = defaultdict(list)
        superseded: set[str] = set()
        observed: dict[str, bool] = {}
        for entry in entries:
            item = self._assess(entry, as_of)
            body = item.receipt
            scope = (
                self._person(body["identity_ref"]),
                body["subject_digest"],
                body["decision_type"],
            )
            previous = body["supersedes"]
            codes = set(item.codes)
            if not _UNATTRIBUTABLE.intersection(codes):
                source = body["source"]
                permalink = source["permalink"]
                timestamped = "posted_at" in source
                if permalink in observed and (timestamped or observed[permalink]):
                    codes.add(R.REVIEW_SOURCE_REUSED)
                    observed[permalink] |= timestamped
                else:
                    observed[permalink] = timestamped
            if self._stale(entry, revisions, subjects):
                codes.add(R.REVIEW_SUBJECT_CHANGED)
            if previous is not None:
                targets = [assessments[previous]]
            elif body["outcome"] == "WITHDRAW":
                targets = [
                    prior
                    for prior in positions[scope]
                    if prior.receipt_digest not in superseded
                    and prior.receipt["decided_at"] <= body["decided_at"]
                    and not _VOID.intersection(prior.codes)
                ]
                if not targets:
                    codes.add(R.REVIEW_WITHDRAWAL_NO_TARGET)
            else:
                targets = []
            for prior in targets:
                if body["decided_at"] < prior.receipt["decided_at"]:
                    codes.add(R.REVIEW_TIME_INVALID)
                elif not _UNATTRIBUTABLE.intersection(codes) and (
                    prior.receipt["outcome"] == "APPROVE"
                    or (
                        R.REVIEW_CONSENT_AMBIGUOUS not in codes
                        and (body["outcome"] != "APPROVE" or not codes)
                    )
                ):
                    superseded.add(prior.receipt_digest)
            item = Assessment(item.receipt_digest, body, _codes(codes))
            assessments[item.receipt_digest] = item
            if body["outcome"] != "WITHDRAW":
                positions[scope].append(item)

        history = []
        for item in assessments.values():
            codes = set(item.codes)
            if item.receipt_digest in superseded:
                codes.add(R.REVIEW_SUPERSEDED)
            history.append(Assessment(item.receipt_digest, item.receipt, _codes(codes)))
        result = tuple(history)
        self._history_cache = as_of, result
        return result

    def history(self, as_of: str) -> tuple[Assessment, ...]:
        """Every recorded decision up to `as_of`, detached from the ledger."""
        return tuple(
            Assessment(item.receipt_digest, deepcopy(item.receipt), item.codes)
            for item in self._history(as_of)
        )

    def decisions(self, subject_digest: str, as_of: str) -> tuple[HumanDecision, ...]:
        """Approvals in force for exactly this digest.

        An objection to the same decision removes the approvals: people who
        disagree have not decided.
        """
        relevant = [
            a for a in self._history(as_of) if a.receipt["subject_digest"] == subject_digest
        ]
        rejected = {a.receipt["decision_type"] for a in relevant if a.rejects}
        return tuple(
            HumanDecision(
                receipt_digest=item.receipt_digest,
                subject_digest=subject_digest,
                decision_type=item.receipt["decision_type"],
                role=item.receipt["role"],
                identity_ref=item.receipt["identity_ref"],
                decided_at=item.receipt["decided_at"],
                expires=item.receipt["expires"],
            )
            for item in relevant
            if item.approves and item.receipt["decision_type"] not in rejected
        )

    def requirements(self, as_of: str) -> tuple[Requirement, ...]:
        """Each decision the current revision of every subject still needs or has."""
        history = self._history(as_of)
        current: dict[str, Mapping[str, Any]] = {}
        older: dict[str, set[str]] = {}
        for entry in self._of("subject", as_of):
            name = entry.body["subject_id"]
            if name in current:
                older.setdefault(name, set()).add(current[name]["digest"])
            current[name] = entry.body
        return tuple(
            self._requirement(current[name], kind, older.get(name, set()), history, as_of)
            for name in sorted(current)
            for kind in sorted(current[name]["required"])
        )

    def _requirement(
        self,
        subject: Mapping[str, Any],
        kind: str,
        older: set[str],
        history: tuple[Assessment, ...],
        as_of: str,
    ) -> Requirement:
        digest = subject["digest"]
        same = [a for a in history if a.receipt["decision_type"] == kind]
        relevant = [a for a in same if a.receipt["subject_digest"] == digest]
        found: set[R] = set()
        if any(a.rejects for a in relevant):
            state = "REJECTED"
            found.add(R.REVIEW_REJECTED)
        elif any(a.approves for a in relevant):
            state = "APPROVED"
        else:
            state = "PENDING"
            found.add(R.REVIEW_PENDING)
            found.update(code for a in relevant for code in a.codes)
            if any(a.receipt["subject_digest"] in older - {digest} for a in same):
                found.add(R.REVIEW_SUBJECT_CHANGED)
            if not self.eligible(digest, kind, as_of):
                found.add(R.REVIEW_NO_ELIGIBLE_REVIEWER)
        return Requirement(subject["subject_id"], digest, kind, state, _codes(found))

    def eligible(self, subject_digest: str, decision_type: str, as_of: str) -> tuple[str, ...]:
        """People who could make this decision. The caller assigns; this never does."""
        _check_instant(as_of)
        names = self._people_with(DECISIONS[decision_type].roles, as_of)
        return tuple(
            sorted(
                name
                for name in names
                if not self.assignment_conflicts(subject_digest, decision_type, name, as_of)
                and (decision_type != "editorial_sole_owner" or self._only_owner(name, as_of))
            )
        )

    def _only_owner(self, identity_ref: str, as_of: str) -> bool:
        owners = self._people_with(frozenset({"release_owner"}), as_of)
        editors = self._people_with(frozenset({"editor"}), as_of)
        return identity_ref in owners and len({self._person(name) for name in editors}) == 1


def new_ledger(project: str = "onconsensus") -> dict[str, Any]:
    return empty_log(project)


def append(document: Mapping[str, Any], kind: str, at: str, body: Mapping[str, Any]) -> Any:
    """A new ledger document with one more entry.

    A conflicted assignment is refused. A receipt that does not count is kept:
    the record shows what was claimed and why it was not accepted.
    """
    if kind == "assignment":
        validate(dict(body), FORMAT.body_contract(kind))
        faults = ReviewLedger(document).assignment_conflicts(
            body["subject_digest"], body["decision_type"], body["identity_ref"], at
        )
        if faults:
            raise OcError(faults[0], "this person cannot be assigned")
    extended = append_entry(FORMAT, document, kind, at, body)
    ReviewLedger(extended)
    return extended
