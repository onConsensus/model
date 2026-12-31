import itertools
import unittest
from typing import Any

from corrections.chain import (
    BEFORE,
    CORRECTION,
    FOLDER,
    LATER,
    NODES,
    NOW,
    confirm,
    event,
    files,
    link,
    name,
    node,
    record,
)
from index.repository import SITE, Repository
from oc.core.canonical import canonical_bytes
from oc.core.errors import OcError
from oc.core.interfaces import ClaimView
from oc.corrections.connect import CorrectedClaims, site_nodes, withdraw_from
from oc.corrections.impact import impact, public_view
from oc.corrections.log import Record
from oc.corrections.state import State, Timeline
from oc_testing import Case, read_tree, run_cli
from retrieval.libraries import library

NAMES = {name(n["name"]): n["name"] for n in NODES}


class Base(Case):
    def states(self, document: Any, as_of: str = NOW, known: str | None = None) -> dict[str, str]:
        """Every node that is not simply current."""
        found = Timeline(Record(document)).states(as_of, known)
        return {NAMES.get(d, d): s.state for d, s in found.items() if s.state != "current"}

    def state(self, document: Any, text: str, as_of: str = NOW) -> State:
        return Timeline(Record(document)).states(as_of)[name(text)]

    def codes(self, state: State) -> set[str]:
        return {c.removeprefix("CORRECTIONS_") for c in state.codes}


STALE = dict.fromkeys(("claim", "article", "answer", "index", "archived", "case"), "stale")


class Propagation(Base):
    def test_a_partial_correction_does_not_restore_blocked_dependencies(self) -> None:
        nodes = [
            node("source", "source"),
            node("claim", "claim", link("source")),
            node("claim-2", "claim"),
            node("answer", "cached_answer", link("claim", 40, 41)),
        ]
        partial = event(
            "fix-part",
            "correction",
            "claim",
            successor=name("claim-2"),
            affected=[{"start_line": 11, "end_line": 11}],
        )
        for stop in (
            event("withdrawn", "source_withdrawal", "source"),
            event("held", "embargo_change", "claim", embargo_until=LATER),
        ):
            for acknowledged in (True, False):
                doc = Record(record(stop, partial, nodes=nodes, confirmed=acknowledged))
                answer = Timeline(doc).states(NOW)[name("answer")]
                self.assertEqual(answer.state, "stale")

    def test_a_supersession_replaces_the_whole_revision(self) -> None:
        supersede = event("supersede", "supersession", "source", successor=name("source-2"))
        found = self.state(record(supersede), "source")
        self.assertEqual((found.state, found.successor), ("replaced", name("source-2")))
        self.assertEqual(self.state(record(supersede), "answer").state, "stale")

    def test_two_hops_and_the_affected_lines(self) -> None:
        document = record(CORRECTION)
        # The citation uses other lines and the list only mentions the article.
        self.assertEqual(
            self.states(document),
            {"source": "replaced", "citation": "recheck", "list": "recheck"} | STALE,
        )
        self.assertEqual(self.state(document, "source").successor, name("source-2"))
        found = self.state(document, "index")
        self.assertEqual([NAMES[d] for d in found.via], ["source", "claim", "answer", "index"])

    def test_clean_control(self) -> None:
        self.assertEqual(self.states(record()), {})
        report = impact(Record(record()), NOW)
        self.assertEqual((report["nodes"], report["actions"], report["unresolved"]), ([], [], []))

    def test_withdrawal_without_replacement(self) -> None:
        document = record(event("gone", "source_withdrawal", "source"))
        found = self.states(document)
        self.assertEqual(found, {"source": "withdrawn", "citation": "stale", "list": "recheck"}
                         | STALE)  # fmt: skip
        self.assertIsNone(self.state(document, "source").successor)
        self.assertEqual(impact(Record(document), NOW)["unresolved"], [])

    def test_doubt_works_at_once_and_trust_needs_a_receipt(self) -> None:
        document = record(CORRECTION, confirmed=False)
        found = self.state(document, "source")
        self.assertEqual((found.state, found.successor), ("suspended", None))
        self.assertEqual(self.codes(found), {"RECEIPT_MISSING"})
        self.assertEqual(self.states(document)["answer"], "stale")
        body, decision = confirm(CORRECTION)
        for changes in (
            {"decision_type": "scientific_review"}, {"subject_digest": name("other")},
            {"receipt_digest": name("other")}, {"decided_at": LATER}, {"expires": BEFORE},
        ):  # fmt: skip
            with self.subTest(changes):
                document = record() | {"events": [body], "decisions": [decision | changes]}
                self.assertEqual(self.state(document, "source").state, "suspended")
        changed = body | {"successor": name("claim-2")}
        document = record() | {"events": [changed], "decisions": [decision]}
        self.assertEqual(self.state(document, "source").state, "suspended")

    def test_retroactive_correction(self) -> None:
        late = CORRECTION | {"effective_at": "2026-01-01T00:00:00Z"}
        document = record(late)
        # What was known then stays as it was. What is known now about then has changed.
        self.assertEqual(self.states(document, BEFORE), {})
        self.assertEqual(self.states(document, BEFORE, NOW)["answer"], "stale")
        report = impact(Record(document), NOW)
        self.assertEqual([e["retroactive"] for e in report["events"]], [True])
        old = next(n for n in report["nodes"] if n["name"] == "archived")
        self.assertEqual(
            (old["original"], old["amended"], old["archived"]), ("current", "stale", True)
        )
        self.assertNotIn(name("archived"), {a["digest"] for a in report["actions"]})

    def test_a_change_that_is_not_yet_effective(self) -> None:
        document = record(CORRECTION | {"effective_at": "2026-05-01T00:00:00Z"})
        self.assertEqual(self.states(document), {})
        self.assertEqual(self.states(document, LATER)["source"], "replaced")

    def test_embargo_changes(self) -> None:
        nodes = [n | {"embargo_until": "2026-03-05T00:00:00Z"} if n["name"] == "source" else n
                 for n in NODES]  # fmt: skip
        self.assertEqual(
            self.states(record(nodes=nodes), "2026-03-04T00:00:00Z")["article"], "stale"
        )
        self.assertEqual(self.states(record(nodes=nodes)), {})
        longer = event("hold", "embargo_change", "source", embargo_until="2026-04-01T00:00:00Z")
        for confirmed in (True, False):
            document = record(longer, nodes=nodes, confirmed=confirmed)
            self.assertEqual(self.states(document)["source"], "embargoed")
            self.assertEqual(self.states(document, LATER), {})
        endless = event("hold", "embargo_change", "source")
        self.assertEqual(self.states(record(endless), LATER)["source"], "embargoed")
        shorter = event("lift", "embargo_change", "source", embargo_until="2026-03-02T00:00:00Z",
                        recorded_at="2026-03-02T00:00:00Z")  # fmt: skip
        doubtful = record(longer, shorter, nodes=nodes, confirmed=False)
        self.assertEqual(self.states(doubtful)["source"], "embargoed")
        self.assertEqual(self.states(record(longer, shorter, nodes=nodes)), {})

    def test_successors(self) -> None:
        back = event("fix-2", "correction", "source-2", successor=name("source"))
        found = self.state(record(CORRECTION, back), "source")
        self.assertIsNone(found.successor)
        self.assertIn("SUCCESSOR_LOOP", self.codes(found))
        self.assertNotIn("source", {k for k, v in self.states(record(CORRECTION, back)).items()
                                    if v in ("current", "recheck")})  # fmt: skip
        itself = event("fix-3", "correction", "source", successor=name("source"))
        self.assertIn("SUCCESSOR_LOOP", self.codes(self.state(record(itself), "source")))
        onward = event("fix-4", "correction", "source-2", successor=name("claim-2"))
        gone = event("gone", "retraction", "source-2")
        found = self.state(record(CORRECTION, gone), "source")
        self.assertIn("SUCCESSOR_NOT_CURRENT", self.codes(found))
        found = self.state(record(CORRECTION, onward), "source")
        self.assertIn("SUCCESSOR_NOT_CURRENT", self.codes(found))  # claim-2 relies on source-2
        unknown = CORRECTION | {"successor": name("nowhere")}
        self.assertIsNone(self.state(record(unknown), "source").successor)
        other = CORRECTION | {"event_id": "fix-5", "successor": name("claim-2")}
        self.assertIn(
            "SUCCESSORS_DIFFER", self.codes(self.state(record(CORRECTION, other), "source"))
        )
        none = CORRECTION | {"successor": None}
        self.assertIn("SUCCESSOR_MISSING", self.codes(self.state(record(none), "source")))

    def test_an_unknown_dependency_is_not_usable(self) -> None:
        document = record(nodes=[node("claim", "claim", link("lost"))])
        self.assertEqual(self.state(document, "claim").state, "stale")
        self.assertEqual(
            {u["code"] for u in impact(Record(document), NOW)["unresolved"]},
            {"CORRECTIONS_DEPENDENCY_UNKNOWN"},
        )

    def test_no_stale_answer_in_any_small_graph(self) -> None:
        """All graphs of four nodes, with cycles, and every kind of event on the first."""
        pairs = [(a, b) for a in range(4) for b in range(4) if a != b]
        names = [f"n{i}" for i in range(4)]
        events = [
            event("e", k, "n0") for k in ("retraction", "source_withdrawal", "embargo_change")
        ]
        for size in range(4):
            for chosen in itertools.combinations(pairs, size):
                nodes = [node(names[a], "claim", *(link(names[b]) for x, b in chosen if x == a))
                         for a in range(4)]  # fmt: skip
                reach = {0}
                for _ in range(4):
                    reach |= {a for a, b in chosen if b in reach}
                for item in events:
                    found = Timeline(Record(record(item, nodes=nodes))).states(NOW)
                    bad = {i for i in range(4) if not found[name(names[i])].usable}
                    self.assertEqual(bad, reach)


class Reports(Base):
    def test_untracked_target_is_unresolved(self) -> None:
        result = impact(Record(record(event("lost", "source_withdrawal", "untracked"))), NOW)
        self.assertIn(
            {"code": "CORRECTIONS_TARGET_UNKNOWN", "digest": name("untracked"), "owner": None},
            result["unresolved"],
        )
        self.assertEqual(result["actions"], [])

    def test_actions_that_predate_revocation_do_not_complete_repair(self) -> None:
        base = record(CORRECTION)
        actions = impact(Record(base), NOW)["actions"]
        completions = [
            {
                "action_id": a["action_id"],
                "evidence_digest": name("logged"),
                "at": "2026-03-09T00:00:00Z" if a["kind"] == "revoke" else "2026-03-02T00:00:00Z",
            }
            for a in actions
        ]
        report = impact(Record(base | {"completions": completions}), NOW)
        states = {a["kind"]: a["state"] for a in report["actions"]}
        self.assertEqual(states["revoke"], "done")
        self.assertEqual(states["answer_again"], "pending")
        self.assertEqual(states["reindex"], "pending")

    def test_use_stops_before_anything_is_built_again(self) -> None:
        document = record(CORRECTION)
        actions = impact(Record(document), NOW)["actions"]
        revoke = [a for a in actions if a["kind"] == "revoke"]
        self.assertEqual({a["name"] for a in revoke}, {"claim", "answer", "index", "case"})
        later = {a["name"]: a for a in actions if a["kind"] in ("answer_again", "reindex")}
        self.assertEqual({a["state"] for a in later.values()}, {"waiting"})
        self.assertEqual(set(later["index"]["after"]), {a["action_id"] for a in revoke})

        def done(items: Any, at: str = "2026-03-09T00:00:00Z") -> Any:
            completed = [{"action_id": a["action_id"], "evidence_digest": name("log"), "at": at}
                         for a in items]  # fmt: skip
            found = impact(Record(document | {"completions": completed}), NOW)
            return {(a["kind"], a["name"]): a["state"] for a in found["actions"]}

        self.assertEqual(done(revoke[1:])["reindex", "index"], "waiting")
        self.assertEqual(done([later["index"]])["reindex", "index"], "waiting")
        self.assertEqual(done(revoke)["reindex", "index"], "pending")
        self.assertEqual(done(revoke, LATER)["reindex", "index"], "waiting")
        self.assertEqual(set(done(actions).values()), {"done"})
        # Reporting an action as done does not make the old answer usable.
        self.assertEqual(self.states(document)["answer"], "stale")

    def test_owners(self) -> None:
        nodes = [n | {"owner": None} if n["name"] == "case" else n for n in NODES]
        report = impact(Record(record(CORRECTION, nodes=nodes)), NOW)
        self.assertEqual(report["pending_owners"], ["desk", "operator", "science"])
        self.assertIn(
            {"code": "CORRECTIONS_OWNER_MISSING", "digest": name("case"), "owner": None},
            report["unresolved"],
        )

    def test_replay(self) -> None:
        body, decision = confirm(CORRECTION)
        once = record() | {"events": [body], "decisions": [decision]}
        # Twice, also from before the receipt, and in another order.
        twice = once | {"events": [CORRECTION, body, body], "nodes": NODES[::-1]}
        one, two = (canonical_bytes(impact(Record(d), NOW)) for d in (once, twice))
        self.assertEqual(one, two)
        self.assertReason(
            "CORRECTIONS_EVENT_CONFLICT",
            Record,
            once | {"events": [body, body | {"successor": None}]},
        )
        self.assertReason("CORRECTIONS_NODE_REPEATED", Record, record(nodes=[NODES[0]] * 2))
        self.assertReason(
            "CORRECTIONS_FIELD_MISPLACED", Record, record(CORRECTION | {"embargo_until": LATER})
        )

    def test_since(self) -> None:
        second = event("gone", "retraction", "claim-2", recorded_at="2026-03-05T00:00:00Z")
        report = impact(Record(record(CORRECTION, second)), NOW, since="2026-03-02T00:00:00Z")
        self.assertEqual([e["event_id"] for e in report["events"]], ["gone"])
        self.assertEqual({n["name"] for n in report["nodes"]}, {"claim-2", "answer-2"})
        required = next(a["after"] for a in report["actions"] if a["kind"] == "answer_again")
        self.assertGreater(len(required), sum(a["kind"] == "revoke" for a in report["actions"]))

    def test_an_ended_embargo_shows_in_the_report(self) -> None:
        nodes = [n | {"embargo_until": LATER} if n["name"] == "source" else n for n in NODES]
        lift = event("lift", "embargo_change", "source", embargo_until="2026-03-02T00:00:00Z")
        report = impact(Record(record(lift, nodes=nodes)), NOW)
        changes = {n["name"]: (n["original"], n["amended"]) for n in report["nodes"]}
        self.assertEqual(changes["source"], ("embargoed", "current"))
        self.assertEqual(changes["answer"], ("stale", "current"))
        self.assertEqual((report["actions"], report["unresolved"]), ([], []))

    def test_no_private_reason_anywhere(self) -> None:
        hold = event("hold", "embargo_change", "source-2", public_note="SECRET")
        document = record(CORRECTION, hold)
        for value in (impact(Record(document), NOW), public_view(Record(document), NOW)):
            self.assertNotIn(b"PRIVATE", canonical_bytes(value))
            self.assertNotIn(b"SECRET", canonical_bytes(value))

    def test_what_readers_may_know(self) -> None:
        self.assertEqual(public_view(Record(record(CORRECTION)), NOW)["pages"], [
            {"name": "article", "status": "unavailable", "notes": [], "successor": None},
            {"name": "source", "status": "correction", "successor": "source-2",
             "notes": [{"at": "2026-03-01T00:00:00Z", "note": "A number was wrong."}]},
        ])  # fmt: skip
        unconfirmed = public_view(Record(record(CORRECTION, confirmed=False)), NOW)["pages"]
        self.assertEqual({p["status"] for p in unconfirmed}, {"unavailable"})
        hold = event("hold", "embargo_change", "article")
        both = record(event("bad", "retraction", "article", public_note="Wrong."), hold)
        self.assertEqual(public_view(Record(both), NOW)["pages"], [])


class Connections(Base):
    def test_old_usable_claim_revision_cannot_restore_a_withdrawn_one(self) -> None:
        class Claims:
            def claim(self, claim_id: str, as_of: str) -> ClaimView:
                return ClaimView(claim_id, "A synthetic statement.", "active", None, (), "record")

        older = node("claim-old", "claim") | {"name": "claim"}
        withdrawn = event("new-withdrawal", "retraction", "claim")
        timeline = Timeline(Record(record(withdrawn, nodes=[*NODES, older])))
        conservative = CorrectedClaims(Claims(), timeline, NOW)
        exact = CorrectedClaims(
            Claims(), timeline, NOW, version_digest=lambda view, at: name("claim")
        )
        old = CorrectedClaims(
            Claims(), timeline, NOW, version_digest=lambda view, at: name("claim-old")
        )
        self.assertEqual(conservative.claim("claim", NOW).state, "withdrawn")
        self.assertEqual(exact.claim("claim", NOW).state, "withdrawn")
        self.assertEqual(old.claim("claim", NOW).state, "active")

    def test_real_local_retrieval_store_purges_derived_answers(self) -> None:
        local = library()
        self.addCleanup(local.store.close)
        source = local.ref("lease")
        gate = local.gate()
        local.store.put_derived(
            "test-answer", "answer", {"state": "synthetic"}, [source.digest], local.rights.revision
        )
        self.assertIsNotNone(local.store.get_derived("test-answer", gate))
        nodes = [node("lease", "source") | {"digest": source.digest}]
        change = event("pull-lease", "source_withdrawal", "lease") | {"target": source.digest}
        timeline = Timeline(Record(record(change, nodes=nodes)))
        self.assertEqual(withdraw_from(local.store, timeline, NOW), [source.digest])
        self.assertIsNone(local.store.get_derived("test-answer", gate))
        self.assertTrue(local.store.withdrawn(source.digest))

    def test_claims_follow_corrections(self) -> None:
        class Claims:
            def claim(self, claim_id: str, as_of: str) -> ClaimView:
                return ClaimView(claim_id, "Text.", "active", None, (), "record")

        def ask(document: Any, claim: str) -> str:
            return (
                CorrectedClaims(Claims(), Timeline(Record(document)), NOW).claim(claim, NOW).state
            )

        self.assertEqual(ask(record(), "claim"), "active")
        self.assertEqual(ask(record(CORRECTION), "claim"), "withdrawn")
        self.assertEqual(ask(record(CORRECTION), "claim-2"), "active")
        doubt = record(event("e", "retraction", "claim"), confirmed=False)
        self.assertEqual(ask(doubt, "claim"), "disputed")
        self.assertReason("CORRECTIONS_NODE_UNKNOWN", ask, record(), "unlisted")

    def test_no_fresh_answer_after_revocation(self) -> None:
        line = Timeline(Record(record(CORRECTION)))
        line.require_usable(name("answer"), BEFORE, BEFORE)
        self.assertReason("CORRECTIONS_NOT_CURRENT", line.require_usable, name("answer"), NOW, NOW)
        self.assertReason("CORRECTIONS_NODE_UNKNOWN", line.require_usable, name("x"), NOW, NOW)

    def test_only_confirmed_withdrawals_leave_a_store(self) -> None:
        class Store:
            def __init__(self) -> None:
                self.gone: list[str] = []

            def withdraw(self, digest: str, reason_code: str, at: str) -> None:
                self.gone.append(NAMES[digest])

        gone = event("gone", "source_withdrawal", "source")
        for confirmed, expected in ((True, ["source"]), (False, [])):
            store = Store()
            withdraw_from(store, Timeline(Record(record(gone, confirmed=confirmed))), NOW)
            self.assertEqual(store.gone, expected)

    def test_the_publication_as_nodes(self) -> None:
        nodes = site_nodes(Repository(self, SITE).index(), "2026-02-15T00:00:00Z")
        by = {n["name"]: n for n in nodes}
        names = {n["digest"]: n["name"] for n in nodes}
        ballots = by["_posts/2026-01-01-tern-ballots.md"]
        self.assertEqual(
            [(names[d["digest"]], d["relation"]) for d in ballots["depends_on"]],
            [("_papers/tern-original.md", "relies_on")],
        )
        self.assertEqual([d["relation"] for d in by["_lists/start.md"]["depends_on"]], ["mentions"])
        kelp = by["_posts/2026-02-01-kelp-reads.md"]
        self.assertEqual((kelp["public"], kelp["embargo_until"]), (False, "2026-03-01T00:00:00Z"))

    def test_command_line(self) -> None:
        self.assertEqual(read_tree(FOLDER), files())
        for file, code in (("correction", 4), ("unchanged", 0), ("withdrawal-unconfirmed", 4)):
            args = ("corrections", "impact", str(FOLDER / f"{file}.json"), "--as-of", NOW)
            self.assertEqual(run_cli(*args)[0], code)
            self.assertEqual(run_cli(*args), run_cli(*args))
        code, seen = run_cli("corrections", "public", str(FOLDER / "correction.json"),
                             "--as-of", NOW)  # fmt: skip
        self.assertEqual((code, len(seen["pages"])), (0, 2))


class Summaries(Case):
    def test_summary_is_revoked_before_rebuild_and_inherited_by_answers(self) -> None:
        nodes = [
            *NODES,
            node("summary", "summary", link("citation"), link("article", relation="mentions")),
            node("summary-answer", "cached_answer", link("summary")),
        ]
        data = Record(record(CORRECTION, nodes=nodes))
        line = Timeline(data)
        self.assertEqual(line.states(BEFORE)[name("summary")].state, "current")
        states = line.states(NOW)
        self.assertEqual(states[name("summary")].state, "stale")
        self.assertEqual(states[name("summary-answer")].state, "stale")
        self.assertEqual(states[name("citation")].state, "recheck")
        with self.assertRaises(OcError):
            line.require_usable(name("summary"), NOW, NOW)
        report = impact(data, NOW)
        planned = {a["kind"]: a for a in report["actions"] if a["digest"] == name("summary")}
        self.assertEqual(planned["revoke"]["state"], "pending")
        self.assertEqual(planned["rebuild"]["state"], "waiting")
        self.assertIn(planned["revoke"]["action_id"], planned["rebuild"]["after"])

    def test_summary_without_recorded_basis_is_unknown(self) -> None:
        data = Record(
            record(
                nodes=[*NODES, node("summary", "summary", link("citation", relation="mentions"))]
            )
        )
        line = Timeline(data)
        self.assertEqual(line.states(NOW)[name("summary")].state, "unknown")
        with self.assertRaises(OcError):
            line.require_usable(name("summary"), NOW, NOW)


if __name__ == "__main__":
    unittest.main()
