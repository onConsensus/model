"""Decide what may serve, and keep it stopped after something went wrong.

The rules that matter most:

- A revoked source, a blocked generation and an open stop survive a rollback, a
  crash and a restored backup.
- The machine may stop, quarantine and roll back on its own. Starting again,
  activating or reinstating needs a person's recorded decision.
- Every change is saved before it takes effect. A rollback first stops serving
  and then switches, so a crash in between leaves the system stopped.
"""

from __future__ import annotations

import copy
import os
import tempfile
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from oc.core.canonical import DIGEST_PATTERN, MAX_SAFE_INTEGER, digest_object, load_file, pretty
from oc.core.contracts import SCHEMA_VERSION, check_version, parse_time
from oc.core.errors import OcError
from oc.core.interfaces import ReviewRegistry
from oc.core.schema import validate
from oc.operations.incidents import INCIDENTS, incident_record
from oc.operations.reasons import OperationsReason as R
from oc.operations.telemetry import check_event, day

ACTIVATION = "generation_activation"
REINSTATEMENT = "generation_reinstatement"
RESTART = "operations_restart"
POLICY = "policy_activation"
DECIDERS = frozenset({"operator", "release_owner"})
REQUIRED_CHECKS = frozenset({"artifact.digest", "rights", "evaluation"})
State = dict[str, Any]
RESOURCE_LIMITS = {
    "duration_ms": "max_duration_ms_per_attempt",
    "peak_memory_bytes": "max_peak_memory_bytes_per_attempt",
}


def _valid(document: Any, name: str) -> Any:
    check_version(document)
    validate(document, f"v1/operations/{name}.schema.json")
    return document


def check_limits(limits: Any) -> dict[str, Any]:
    checked: dict[str, Any] = _valid(limits, "limits")
    return checked


class Store:
    """Two files, each replaced atomically. Restrictions are always written first."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def _write(self, name: str, document: Mapping[str, Any]) -> None:
        path = self._root / name
        handle, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=self._root)
        fresh = Path(temporary)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(pretty(document))
                stream.flush()
                os.fsync(stream.fileno())
            fresh.replace(path)
            directory = os.open(self._root, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            fresh.unlink(missing_ok=True)

    def save(self, state: State, restrictions: Mapping[str, Any]) -> None:
        self._write("restrictions.json", restrictions)
        self._write("control.json", state)

    def load(self) -> tuple[State, dict[str, Any]] | None:
        names = [self._root / name for name in ("control.json", "restrictions.json")]
        present = [path.exists() for path in names]
        if not any(present):
            return None
        if not all(present):
            # Without the restrictions nobody knows what must stay blocked.
            raise OcError(R.OPERATIONS_STATE_INVALID, "one of the two state files is missing")
        state = _valid(load_file(names[0]), "control")
        return state, _valid(load_file(names[1]), "restrictions")


def new_state(policy_revision: str, limits: Mapping[str, Any]) -> State:
    return {
        "schema_version": SCHEMA_VERSION,
        "sequence": 0,
        "policy_revision": policy_revision,
        "limits_digest": digest_object("operations_limits", dict(limits)),
        "active": {"model": None, "index": None},
        "generations": [],
        "revoked_sources": [],
        "stops": [],
        "pending": [],
        "spend": {
            "day": None, "cost_microusd": 0, "tokens": 0, "reservations": [], "attempts": [],
        },
        "consecutive_failures": 0,
        "journal": [],
    }  # fmt: skip


def _artifact(item: Mapping[str, Any]) -> str:
    return digest_object("operations_artifact", [item["kind"], item["revision"]])


def _problem(state: State, item: Mapping[str, Any]) -> R | None:
    if item["status"] == "WITHDRAWN" or set(item["sources"]) & set(state["revoked_sources"]):
        return R.OPERATIONS_SOURCE_REVOKED
    if item["status"] != "ELIGIBLE" or not item["verified"]:
        return R.OPERATIONS_GENERATION_INELIGIBLE
    if item["policy_revision"] != state["policy_revision"]:
        return R.OPERATIONS_GENERATION_STALE
    return None


def active_problem(state: State) -> R | None:
    """Check that the stored active pointers still refer to permitted generations."""
    for kind, digest in state["active"].items():
        if digest is None:
            if kind == "index":
                return R.OPERATIONS_NO_GENERATION
            continue
        matching = [item for item in state["generations"] if item["generation_digest"] == digest]
        if len(matching) != 1 or matching[0]["kind"] != kind:
            return R.OPERATIONS_STATE_INVALID
        item = matching[0]
        if problem := _problem(state, item):
            return problem
        if item["activated_at"] is None:
            return R.OPERATIONS_STATE_INVALID
    return None


def needs_recovery(state: State, restrictions: Mapping[str, Any]) -> bool:
    checkpoint = restrictions.get("checkpoint")
    withdrawn = set(restrictions.get("withdrawn_artifacts", [])) | {
        _artifact(item) for item in state["generations"] if item["status"] == "WITHDRAWN"
    }
    blocked = set(restrictions["blocked_generations"])
    return bool(
        restrictions["sequence"] != state["sequence"]
        or restrictions["stops"] != state["stops"]
        or restrictions["revoked_sources"] != state["revoked_sources"]
        or any(
            item["status"] == "ELIGIBLE"
            and (item["generation_digest"] in blocked or _artifact(item) in withdrawn)
            for item in state["generations"]
        )
        or (
            checkpoint is not None
            and checkpoint["control_digest"] != digest_object("operations_control", state)
        )
    )


class Controller:
    """All changes go through `_change`, which saves the new state or raises."""

    def __init__(
        self, store: Store, limits: Any, policy_revision: str, reviews: ReviewRegistry
    ) -> None:
        self._store = store
        self._limits = check_limits(limits)
        self._reviews = reviews
        # Blocked generations that the loaded state does not know about.
        self._forgotten: set[str] = set()
        self._held_artifacts: set[str] = set()
        self._withdrawn_artifacts: set[str] = set()
        self._save_failed = False
        loaded = store.load()
        if loaded is None:
            self._state = _valid(new_state(policy_revision, limits), "control")
            return
        self._state, restrictions = loaded
        checkpoint = restrictions.get("checkpoint")
        persisted_policy = (
            checkpoint["policy_revision"] if checkpoint else self._state["policy_revision"]
        )
        if persisted_policy != policy_revision:
            raise OcError(R.OPERATIONS_GENERATION_STALE, "the state was made under another policy")
        if self._state["limits_digest"] != digest_object("operations_limits", limits):
            raise OcError(R.OPERATIONS_STATE_INVALID, "the state was made with other limits")
        self._recover(restrictions)

    # Reading

    @property
    def state(self) -> State:
        return copy.deepcopy(self._state)

    def may_serve(self) -> bool:
        state = self._state
        return (
            not self._save_failed
            and not state["stops"]
            and not state["pending"]
            and active_problem(state) is None
        )

    def may_use_source(self, digest: str) -> bool:
        return bool(
            not self._save_failed
            and isinstance(digest, str)
            and DIGEST_PATTERN.fullmatch(digest)
            and digest not in self._state["revoked_sources"]
        )

    def require_route(
        self,
        *,
        index_revision: str,
        policy_revision: str,
        model_revision: str | None = None,
        sources: Collection[str] = (),
    ) -> None:
        """Check exact revisions before opening an index or handing off to a worker."""
        state = self._state
        if not self.may_serve():
            raise OcError(R.OPERATIONS_STOPPED, "serving is stopped")
        if policy_revision != state["policy_revision"]:
            raise OcError(R.OPERATIONS_GENERATION_STALE, "the route policy is stale")
        for kind, revision in (("index", index_revision), ("model", model_revision)):
            if kind == "model" and revision is None:
                continue
            active = state["active"][kind]
            if active is None or self._generation(state, active)["revision"] != revision:
                raise OcError(R.OPERATIONS_GENERATION_STALE, "the route generation is stale")
        if any(not self.may_use_source(source) for source in sources):
            raise OcError(R.OPERATIONS_SOURCE_REVOKED, "the route names a blocked source")

    def restart_subjects(self) -> dict[str, str]:
        """For each open stop, the digest a restart decision has to name."""
        return {
            digest_object("operations_stop", stop): stop["code"] for stop in self._state["stops"]
        }

    # Changing

    def _change(
        self, edit: Callable[[State], None], *,
        recovery_link: tuple[int, str] | None = None, sequence_floor: int = 0,
    ) -> None:  # fmt: skip
        if self._save_failed:
            raise OcError(R.OPERATIONS_STATE_INVALID, "reopen and recover the state first")
        prior_sequence, prior_digest = recovery_link or (
            self._state["sequence"],
            digest_object("operations_control", self._state),
        )
        state = copy.deepcopy(self._state)
        state["sequence"] = max(state["sequence"], sequence_floor)
        edit(state)
        state["sequence"] = max([state["sequence"] + 1, *(j["sequence"] for j in state["journal"])])
        _valid(state, "control")
        held_artifacts = self._held_artifacts | {
            _artifact(item) for item in state["generations"] if item["status"] != "ELIGIBLE"
        }
        withdrawn_artifacts = self._withdrawn_artifacts | {
            _artifact(item) for item in state["generations"] if item["status"] == "WITHDRAWN"
        }
        restrictions = {
            "schema_version": SCHEMA_VERSION,
            "sequence": state["sequence"],
            "previous_sequence": prior_sequence,
            "revoked_sources": state["revoked_sources"],
            "blocked_generations": sorted(
                {g["generation_digest"] for g in state["generations"] if g["status"] != "ELIGIBLE"}
                | self._forgotten
            ),
            "held_artifacts": sorted(held_artifacts),
            "withdrawn_artifacts": sorted(withdrawn_artifacts),
            "stops": state["stops"],
            "checkpoint": {
                "control_digest": digest_object("operations_control", state),
                "previous_digest": prior_digest,
                "policy_revision": state["policy_revision"],
                "spend": state["spend"],
                "consecutive_failures": state["consecutive_failures"],
            },
        }
        try:
            self._store.save(state, restrictions)
        except OSError:
            # What cannot be recorded must not keep the system running.
            self._save_failed = True
            known = self._state["stops"]
            lost = [(s["code"], s["day"]) for s in state["stops"] if s not in known]
            for code, on in lost or [(R.OPERATIONS_STATE_INVALID.value, state["spend"]["day"])]:
                self._stop(self._state, code, on)
            raise
        self._state = state
        self._held_artifacts = held_artifacts
        self._withdrawn_artifacts = withdrawn_artifacts

    @staticmethod
    def _log(
        state: State, action: str, code: str | None = None, subject: str | None = None,
        decision: str | None = None,
    ) -> int:  # fmt: skip
        last = max([state["sequence"], *(item["sequence"] for item in state["journal"])])
        state["journal"].append(
            {
                "sequence": last + 1,
                "action": action,
                "code": code,
                "subject_digest": subject,
                "decision_digest": decision,
            }
        )
        return int(last + 1)

    def _decision(self, kind: str, subject: str, as_of: str) -> str:
        """The person's decision for exactly this subject, or a refusal."""
        now = parse_time(as_of)
        for item in self._reviews.decisions(subject, as_of):
            if (
                item.decision_type == kind
                and item.subject_digest == subject
                and item.role in DECIDERS
                and parse_time(item.decided_at) <= now
                and (item.expires is None or parse_time(item.expires) > now)
            ):
                return item.receipt_digest
        raise OcError(R.OPERATIONS_DECISION_MISSING, f"needs a recorded {kind} decision")

    # Generations

    def _generation(self, state: State, digest: str) -> dict[str, Any]:
        for item in state["generations"]:
            if item["generation_digest"] == digest:
                found: dict[str, Any] = item
                return found
        raise OcError(R.OPERATIONS_GENERATION_UNKNOWN, "this generation was never admitted")

    def admit(self, generation: Any) -> str:
        """Record a generation. One that fails or lacks a check is quarantined."""
        _valid(generation, "generation")
        digest = digest_object("operations_generation", generation)
        checks: dict[str, set[str]] = {}
        for check in generation["checks"]:
            checks.setdefault(check["check"], set()).add(check["outcome"])
        verified = checks.keys() >= REQUIRED_CHECKS and all(v == {"PASS"} for v in checks.values())
        code = None
        artifact = _artifact(generation)
        if artifact in self._withdrawn_artifacts or set(generation["sources"]) & set(
            self._state["revoked_sources"]
        ):
            code = R.OPERATIONS_SOURCE_REVOKED.value
        elif not verified:
            code = R.OPERATIONS_GENERATION_UNVERIFIED.value
        elif digest in self._forgotten or artifact in self._held_artifacts:
            code = R.OPERATIONS_GENERATION_INELIGIBLE.value

        def edit(state: State) -> None:
            if any(item["generation_digest"] == digest for item in state["generations"]):
                raise OcError(R.OPERATIONS_GENERATION_INELIGIBLE, "it was admitted before")
            if code == R.OPERATIONS_SOURCE_REVOKED:
                for item in state["generations"]:
                    if _artifact(item) == artifact and item["status"] != "WITHDRAWN":
                        self._block(state, item, "WITHDRAWN", code)
            sequence = self._log(state, "QUARANTINE" if code else "ADMIT", code, digest)
            state["generations"].append(
                {
                    "generation_digest": digest,
                    "kind": generation["kind"],
                    "revision": generation["revision"],
                    "policy_revision": generation["policy_revision"],
                    "sources": sorted(generation["sources"]),
                    "verified": verified,
                    "status": (
                        "WITHDRAWN"
                        if code == R.OPERATIONS_SOURCE_REVOKED
                        else "QUARANTINED"
                        if code
                        else "ELIGIBLE"
                    ),  # fmt: skip
                    "reason_code": code,
                    "changed_at": sequence,
                    "activated_at": None,
                }
            )

        self._change(edit)
        self._forgotten.discard(digest)
        self._finish_rollback()
        return digest

    def activate(self, digest: str, as_of: str) -> None:
        """Serve with a generation that a person approved for use."""
        decision = self._decision(ACTIVATION, digest, as_of)

        def edit(state: State) -> None:
            item = self._generation(state, digest)
            if problem := _problem(state, item):
                raise OcError(problem, "this generation may not serve")
            if state["pending"]:
                raise OcError(R.OPERATIONS_STOPPED, "a rollback is not finished")
            state["active"][item["kind"]] = digest
            item["activated_at"] = self._log(state, "ACTIVATE", None, digest, decision)

        self._change(edit)

    def quarantine(self, digest: str, code: str) -> None:
        """Block a generation. If it is in use, roll back to the last permitted one."""
        if code not in R:
            raise OcError(R.OPERATIONS_EVENT_REFUSED, "unknown operations code")
        self._quarantine([digest], code)

    def _quarantine(self, digests: Sequence[str], code: str) -> None:
        def edit(state: State) -> None:
            named = [self._generation(state, digest) for digest in digests]
            # The same artifact may have been admitted more than once.
            artifacts = {(item["kind"], item["revision"]) for item in named}
            for item in state["generations"]:
                if (item["kind"], item["revision"]) in artifacts:
                    self._block(state, item, "QUARANTINED", code)

        self._change(edit)
        self._finish_rollback()

    def _block(self, state: State, item: dict[str, Any], status: str, code: str) -> None:
        if item["status"] != "WITHDRAWN":
            item["status"], item["reason_code"] = status, code
        item["changed_at"] = self._log(state, "QUARANTINE", code, item["generation_digest"])
        item["activated_at"] = None
        self._detach(state)

    def _detach(self, state: State) -> None:
        """Stop using any active generation that may no longer serve."""
        for kind in ("model", "index"):
            digest = state["active"][kind]
            if digest is not None and _problem(state, self._generation(state, digest)):
                state["active"][kind] = None
                state["pending"] = sorted({*state["pending"], kind})
                self._log(state, "ROLLBACK_STARTED", None, digest)

    def _finish_rollback(self) -> None:
        """Switch to the generation that was active last and may still serve."""

        def edit(state: State) -> None:
            for kind in state["pending"]:
                permitted = [
                    item for item in state["generations"]
                    if item["kind"] == kind
                    and item["activated_at"] is not None
                    and _problem(state, item) is None
                ]  # fmt: skip
                best = max(permitted, key=lambda item: int(item["activated_at"]), default=None)
                if best is None:
                    self._log(state, "ROLLBACK_EMPTY", R.OPERATIONS_NO_GENERATION.value)
                    self._stop(state, R.OPERATIONS_NO_GENERATION.value, state["spend"]["day"])
                else:
                    state["active"][kind] = best["generation_digest"]
                    self._log(state, "ROLLBACK_FINISHED", None, best["generation_digest"])
            state["pending"] = []

        if self._state["pending"]:
            self._change(edit)

    def reinstate(self, digest: str, as_of: str) -> None:
        """Lift a quarantine after a person's decision about this quarantine."""
        item = self._generation(self._state, digest)
        decision = self._decision(REINSTATEMENT, reinstatement_subject(item), as_of)

        def edit(state: State) -> None:
            held = self._generation(state, digest)
            if held["status"] != "QUARANTINED":
                raise OcError(R.OPERATIONS_GENERATION_INELIGIBLE, "it is not in quarantine")
            if not held["verified"]:
                raise OcError(R.OPERATIONS_GENERATION_UNVERIFIED, "its checks never passed")
            if set(held["sources"]) & set(state["revoked_sources"]):
                raise OcError(R.OPERATIONS_SOURCE_REVOKED, "it contains a revoked source")
            held["status"], held["reason_code"] = "ELIGIBLE", None
            held["changed_at"] = self._log(state, "REINSTATE", None, digest, decision)

        self._change(edit)

    def revoke_source(self, digest: str) -> None:
        """Block a source for good, and every generation that contains it."""

        def edit(state: State) -> None:
            if digest not in state["revoked_sources"]:
                state["revoked_sources"] = sorted([*state["revoked_sources"], digest])
                self._log(state, "REVOKE", R.OPERATIONS_SOURCE_REVOKED.value, digest)
            affected = {
                _artifact(item) for item in state["generations"] if digest in item["sources"]
            }
            for item in state["generations"]:
                if _artifact(item) in affected and item["status"] != "WITHDRAWN":
                    self._block(state, item, "WITHDRAWN", R.OPERATIONS_SOURCE_REVOKED.value)

        self._change(edit)
        self._finish_rollback()

    def change_policy(self, revision: str, as_of: str) -> None:
        """Adopt another policy. Generations made under the old one become stale."""
        decision = self._decision(POLICY, revision, as_of)

        def edit(state: State) -> None:
            state["policy_revision"] = revision
            self._log(state, "POLICY", None, revision, decision)
            self._detach(state)

        self._change(edit)
        self._finish_rollback()

    # Stops

    def _stop(self, state: State, code: str, on: str | None) -> None:
        sequence = self._log(state, "STOP", code)
        state["stops"].append(
            {
                "sequence": sequence,
                "code": code,
                "day": on or "1970-01-01T00:00:00Z",
                "model": state["active"]["model"],
                "index": state["active"]["index"],
            }
        )

    def stop(self, code: str, as_of: str) -> None:
        if code not in R:
            raise OcError(R.OPERATIONS_EVENT_REFUSED, "unknown operations code")
        self._change(lambda state: self._stop(state, code, day(as_of)))

    def kill(self, as_of: str) -> None:
        """The local kill switch. Anyone may use it; restarting takes a decision."""
        self.stop(R.OPERATIONS_KILL_SWITCH.value, as_of)

    def acknowledge(self, subject: str, as_of: str) -> None:
        """Close one stop after a person decided about exactly that stop."""
        if subject not in self.restart_subjects():
            raise OcError(R.OPERATIONS_DECISION_MISSING, "there is no such open stop")
        decision = self._decision(RESTART, subject, as_of)

        def edit(state: State) -> None:
            state["stops"] = [
                item for item in state["stops"]
                if digest_object("operations_stop", item) != subject
            ]  # fmt: skip
            state["consecutive_failures"] = 0
            self._log(state, "ACKNOWLEDGE", None, subject, decision)

        self._change(edit)

    def _recover(self, restrictions: Mapping[str, Any]) -> None:
        """Finish or refuse whatever a crash or a restored backup left behind."""
        blocked = set(restrictions["blocked_generations"])
        self._forgotten = blocked - {g["generation_digest"] for g in self._state["generations"]}
        self._held_artifacts = set(restrictions.get("held_artifacts", [])) | {
            _artifact(item) for item in self._state["generations"] if item["status"] != "ELIGIBLE"
        }
        self._withdrawn_artifacts = set(restrictions.get("withdrawn_artifacts", [])) | {
            _artifact(item) for item in self._state["generations"] if item["status"] == "WITHDRAWN"
        }
        sequence = self._state["sequence"]
        checkpoint = restrictions.get("checkpoint")
        control_digest = digest_object("operations_control", self._state)
        if restrictions["sequence"] < sequence:
            raise OcError(R.OPERATIONS_STATE_RESTORED, "the restrictions are older than control")
        interrupted = (
            checkpoint is not None
            and restrictions["previous_sequence"] == sequence
            and checkpoint["previous_digest"] == control_digest
            and restrictions["sequence"] > sequence
        )

        def edit(state: State) -> None:
            if checkpoint is not None:
                # Restore the latest debits and reservations even when control
                # still has the old copy. Otherwise a crash can refund a call.
                for name in ("spend", "consecutive_failures", "policy_revision"):
                    state[name] = checkpoint[name]
            state["revoked_sources"] = sorted(
                {*state["revoked_sources"], *restrictions["revoked_sources"]}
            )
            withdrawn = self._withdrawn_artifacts | {
                _artifact(item)
                for item in state["generations"]
                if set(item["sources"]) & set(state["revoked_sources"])
            }
            for item in state["generations"]:
                if _artifact(item) in withdrawn:
                    if item["status"] != "WITHDRAWN":
                        self._block(state, item, "WITHDRAWN", R.OPERATIONS_SOURCE_REVOKED.value)
                elif item["generation_digest"] in blocked and item["status"] == "ELIGIBLE":
                    self._block(state, item, "QUARANTINED", R.OPERATIONS_STATE_RESTORED.value)
            self._detach(state)
            state["stops"] += [s for s in restrictions["stops"] if s not in state["stops"]]
            self._log(state, "RECOVERED")
            if not interrupted:
                self._stop(state, R.OPERATIONS_STATE_RESTORED.value, state["spend"]["day"])

        if needs_recovery(self._state, restrictions):
            # Continue above every sequence number that was already used. Keep the
            # old link, so a crash during recovery leads to the same conclusion.
            self._change(
                edit, sequence_floor=restrictions["sequence"], recovery_link=(
                    restrictions["previous_sequence"],
                    checkpoint["previous_digest"] if checkpoint else control_digest,
                )
            )  # fmt: skip
        self._finish_rollback()

    # Budget and breaker

    def reserve(
        self, task_digest: str, attempt: int, as_of: str, *,
        cost_microusd: int | None, tokens: int | None,
        duration_ms: int | None = None, peak_memory_bytes: int | None = None,
    ) -> None:  # fmt: skip
        """Hold budget before an attempt. Nothing may run without a reservation."""
        limits, today = self._limits, day(as_of)
        if not self.may_serve():
            raise OcError(R.OPERATIONS_STOPPED, "serving is stopped")
        if cost_microusd is None or tokens is None:
            raise OcError(R.OPERATIONS_COST_UNKNOWN, "an attempt needs an upper bound for its cost")
        resources = {"duration_ms": duration_ms, "peak_memory_bytes": peak_memory_bytes}
        bounded: dict[str, int] = {}
        for name, limit in RESOURCE_LIMITS.items():
            amount = resources[name]
            if amount is None:
                if limit in limits:
                    raise OcError(R.OPERATIONS_RESOURCE_UNKNOWN, "a resource bound is required")
            elif type(amount) is not int or not 0 <= amount <= MAX_SAFE_INTEGER:
                raise OcError(R.OPERATIONS_EVENT_REFUSED, "invalid resource bound")
            else:
                bounded[name] = amount
        if (
            any(
                type(value) is not int or not 0 <= value <= MAX_SAFE_INTEGER
                for value in (cost_microusd, tokens, attempt)
            )
            or not isinstance(task_digest, str)
            or not DIGEST_PATTERN.fullmatch(task_digest)
        ):
            raise OcError(R.OPERATIONS_EVENT_REFUSED, "invalid reservation")
        spend = self._state["spend"]
        if spend["day"] is not None and today < spend["day"]:
            raise OcError(R.OPERATIONS_CLOCK_REVERSED, "the day is before the last recorded day")
        attempts = [a["attempt"] for a in spend["attempts"] if a["task_digest"] == task_digest]
        if attempt in attempts:
            raise OcError(R.OPERATIONS_ATTEMPT_CONFLICT, "this attempt was already reserved")
        if attempt != len(attempts) + 1 or attempt > limits["max_attempts_per_task"]:
            raise OcError(R.OPERATIONS_TOO_MANY_ATTEMPTS, "no further attempt is allowed")
        same = spend["day"] == today
        held = spend["reservations"]
        cost = cost_microusd + (spend["cost_microusd"] if same else 0)
        cost += sum(item["cost_microusd"] for item in held)
        used = tokens + (spend["tokens"] if same else 0) + sum(item["tokens"] for item in held)
        if (
            cost_microusd > limits["max_cost_microusd_per_attempt"]
            or cost > limits["max_cost_microusd_per_day"]
            or used > limits["max_tokens_per_day"]
            or any(
                bounded[name] > limits[limit]
                for name, limit in RESOURCE_LIMITS.items()
                if limit in limits
            )
        ):
            raise OcError(R.OPERATIONS_BUDGET_EXCEEDED, "the attempt does not fit the budget")

        def edit(state: State) -> None:
            spend = state["spend"]
            if spend["day"] != today:
                spend |= {"day": today, "cost_microusd": 0, "tokens": 0}
            entry = {"task_digest": task_digest, "attempt": attempt}
            spend["attempts"].append(entry)
            spend["reservations"].append(
                entry | {"cost_microusd": cost_microusd, "tokens": tokens} | bounded
            )

        self._change(edit)

    def settle(self, event: Any) -> None:
        """Replace a reservation by the real use. Each attempt is charged once."""
        event = check_event(event)
        key = (event["task_digest"], event["attempt"])
        reserved = self._state["spend"]["reservations"]
        held = next((r for r in reserved if (r["task_digest"], r["attempt"]) == key), None)
        if held is None:
            raise OcError(R.OPERATIONS_ATTEMPT_CONFLICT, "nothing is reserved for this attempt")
        limits = self._limits
        resources = {
            "duration_ms": event["duration_ms"],
            "peak_memory_bytes": event["resources"]["peak_memory_bytes"],
        }

        def edit(state: State) -> None:
            spend = state["spend"]
            if event["recorded_on"] > spend["day"]:
                spend |= {"day": event["recorded_on"], "cost_microusd": 0, "tokens": 0}
            spend["reservations"] = [r for r in spend["reservations"] if r != held]
            accounting_overflow = False
            for name in ("cost_microusd", "tokens"):
                # An unknown amount is charged at its upper bound and stops serving.
                total = spend[name] + (held[name] if event[name] is None else event[name])
                accounting_overflow |= total > MAX_SAFE_INTEGER
                spend[name] = min(total, MAX_SAFE_INTEGER)
            if event["cost_microusd"] is None or event["tokens"] is None:
                self._stop(state, R.OPERATIONS_COST_UNKNOWN.value, spend["day"])
            if (
                accounting_overflow
                or any(
                    event[name] is not None and event[name] > held[name]
                    for name in ("cost_microusd", "tokens")
                )
                or spend["cost_microusd"] > limits["max_cost_microusd_per_day"]
                or spend["tokens"] > limits["max_tokens_per_day"]
                or any(
                    resources[name] is not None and resources[name] > held[name]
                    for name in RESOURCE_LIMITS
                    if name in held
                )
            ):
                self._stop(state, R.OPERATIONS_BUDGET_EXCEEDED.value, spend["day"])
            if any(resources[name] is None for name in RESOURCE_LIMITS if name in held):
                self._stop(state, R.OPERATIONS_RESOURCE_UNKNOWN.value, spend["day"])
            failed = event["outcome"] == "FAILED"
            state["consecutive_failures"] = state["consecutive_failures"] + 1 if failed else 0
            if failed and state["consecutive_failures"] == limits["max_consecutive_failures"]:
                self._stop(state, R.OPERATIONS_REPEATED_FAILURE.value, spend["day"])

        self._change(edit)

    # Incidents

    def contain(self, incident_class: str, events: Sequence[Any], as_of: str) -> dict[str, Any]:
        """Apply what the class requires and return the record of it."""
        before, code = self.state, R.OPERATIONS_INCIDENT.value
        try:
            if incident_class not in INCIDENTS:
                raise OcError(R.OPERATIONS_EVENT_REFUSED, "there is no such incident class")
            used = [check_event(event)["revisions"] for event in events]
        except OcError:
            # An incident nobody can describe is still an incident.
            self.stop(code, as_of)
            raise
        found = [
            [g["generation_digest"] for g in before["generations"] if r[g["kind"]] == g["revision"]]
            for r in used
        ]
        if INCIDENTS[incident_class].containment == "STOP" or not found or not all(found):
            # Also if the origin of any event is unknown: nothing can be singled out.
            self.stop(code, as_of)
        else:
            self._quarantine([digest for digests in found for digest in digests], code)
        return incident_record(
            incident_class, as_of, events, before, self._state, list(self.restart_subjects())
        )


def reinstatement_subject(generation: Mapping[str, Any]) -> str:
    """The digest a reinstatement decision has to name: this generation, this quarantine."""
    names = ("generation_digest", "changed_at", "reason_code")
    return digest_object("operations_reinstatement", {name: generation[name] for name in names})
