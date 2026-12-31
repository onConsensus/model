import shutil
import subprocess

import oc_testing
from consensus import traces
from consensus.traces import FOUR, cast, commit, elect, ev, link, members, replicate, trace
from oc.consensus.analyze import analyze
from oc.consensus.membership import explain_change
from oc.consensus.profiles import PROFILES, compare_protocols, protocol_index
from oc.consensus.recordings import read
from oc.consensus.trace import Trace
from oc.core.canonical import digest_object, pretty
from oc.core.contracts import SourceRef
from oc.core.schema import validate
from oc.systems.catalog import catalog

FIXTURE = oc_testing.FIXTURES / "consensus"


def run(document):
    result = analyze(Trace.from_dict(document), catalog())
    validate(result, "v1/consensus/analysis.schema.json")
    return result


def events(profile, items, **changes):
    return run(trace("case", profile, items, **changes))


class Base(oc_testing.Case):
    def named(self, name):
        return run(traces.documents()[name])

    def states(self, result, kind):
        return [row["state"] for row in result["timeline"] if row["type"] == kind]

    def points(self, result):
        return {item["code"] for item in result["unresolved"]}


class Fixtures(Base):
    def test_committed_files_match_the_builder(self):
        self.assertEqual(oc_testing.read_tree(FIXTURE), traces.committed())

    def test_replay_and_exit_codes(self):
        for name, expected in (("raft-transition", 0), ("stopped", 0)):
            path = str(FIXTURE / f"{name}.json")
            first = oc_testing.run_cli("consensus", "analyze", path)
            self.assertEqual(first[0], expected)
            self.assertEqual(first, oc_testing.run_cli("consensus", "analyze", path))


class Membership(Base):
    def test_a_new_configuration_counts_as_soon_as_it_is_stored(self):
        result = self.named("raft-transition")
        self.assertEqual(self.states(result, "committed"), ["SUPPORTED", "SUPPORTED"])
        early = traces.transition()
        del early[-4]  # b's copy of the membership entry
        result = events("raft", early)
        self.assertEqual(self.states(result, "committed"), ["SUPPORTED", "NOT_SUPPORTED"])

    def test_the_library_waits_until_the_change_is_applied(self):
        early = traces.transition()
        del early[-4]
        # Before it is applied the old set of three decides. a alone is not enough,
        # since d has no vote there.
        result = events("etcd-raft", early)
        group = result["timeline"][-3]["quorum"]["groups"][0]
        self.assertEqual((group["present"], group["total_weight"]), (["a"], 3))

    def test_joint_agreement_needs_both_sets(self):
        result = self.named("joint-waiting")
        row = result["timeline"][-1]
        self.assertIn("CONSENSUS_JOINT_QUORUM_NOT_SHOWN", row["codes"])
        self.assertEqual([g["enough"] for g in row["quorum"]["groups"]], [True, False])
        self.assertEqual(row["quorum"]["groups"][1]["missing"], ["a", "d", "e"])
        self.assertIn("CONSENSUS_QUORUM_UNAVAILABLE", result["progress"]["reason_codes"])

    def test_change_of_two_members_has_a_smallest_witness(self):
        single = explain_change("abc", "abcd")
        self.assertTrue(single["single_server_change"] and single["majorities_always_overlap"])
        double = explain_change("abc", "abcde")
        self.assertFalse(double["majorities_always_overlap"])
        self.assertEqual(double["smallest_disjoint_pair"], [["a", "b"], ["c", "d", "e"]])
        self.assertReason("CONSENSUS_CONFIGURATION_INVALID", explain_change, "", "a")

    def test_unknown_membership_is_a_precise_point(self):
        result = self.named("no-membership")
        self.assertEqual(result["progress"]["state"], "NO_DECISION_OBSERVED")
        point = next(i for i in result["unresolved"] if i["code"] == "CONSENSUS_MEMBERSHIP_UNKNOWN")
        self.assertEqual(point["position"], 0)
        self.assertIn("CONSENSUS_TIMING_UNKNOWN", self.points(result))

    def test_an_unexplained_entry_may_be_a_membership_change(self):
        result = events(
            "raft",
            [
                *(ev("stored", n, index=1, entry_epoch=1, value="red") for n in "abc"),
                commit("a", 1, 1, "red"),
            ],
        )
        self.assertEqual(self.states(result, "committed"), ["UNRESOLVED"])
        self.assertIn("CONSENSUS_ENTRY_UNKNOWN", self.points(result))


class Commitment(Base):
    def test_copies_of_an_older_entry_do_not_commit_it(self):
        result = self.named("raft-prior-term")
        self.assertIn("CONSENSUS_PRIOR_EPOCH_ENTRY", result["timeline"][-1]["codes"])
        self.assertEqual(self.states(result, "committed"), ["NOT_SUPPORTED"])
        self.assertIn("CONSENSUS_RULE_NOT_FOLLOWED", result["safety"]["reason_codes"])

    def test_a_later_entry_carries_the_older_one(self):
        result = self.named("raft-prior-term-carried")
        self.assertEqual(self.states(result, "committed"), ["SUPPORTED"])

    def test_an_overwritten_copy_no_longer_counts(self):
        items = [
            *replicate("a", 1, 1, "red", "b"),
            *replicate("c", 2, 1, "blue", "b"),
            commit("a", 1, 1, "red"),
        ]
        self.assertEqual(self.states(events("raft", items), "committed"), ["NOT_SUPPORTED"])

    def test_learners_do_not_count(self):
        model = {"initial_configuration": members("abc", learners="d")}
        items = [*replicate("a", 1, 1, "red", "d"), commit("a", 1, 1, "red")]
        self.assertEqual(
            self.states(events("raft", items, model=model), "committed"), ["NOT_SUPPORTED"]
        )

    def test_a_delayed_member_completes_the_majority(self):
        result = self.named("delayed-return")
        self.assertEqual(result["progress"]["state"], "DECISION_OBSERVED")
        self.assertEqual(result["progress"]["liveness"], "NOT_ESTABLISHED")

    def test_partial_view_names_what_is_missing(self):
        result = self.named("partial-view")
        self.assertEqual(self.states(result, "committed"), ["UNRESOLVED"])
        self.assertLessEqual(
            {"CONSENSUS_MESSAGE_NOT_OBSERVED", "CONSENSUS_RECORDING_INCOMPLETE"},
            self.points(result),
        )
        lost = [i for i in result["unresolved"] if i["code"] == "CONSENSUS_MESSAGE_NOT_OBSERVED"]
        self.assertEqual([item["position"] for item in lost], [2])
        self.assertEqual(result["progress"]["state"], "DECISION_REPORTED")

    def test_acting_while_stopped_is_a_conflict(self):
        items = [ev("down", "b"), *replicate("a", 1, 1, "red", "b")]
        self.assertIn("CONSENSUS_OBSERVATION_CONFLICT", self.points(events("raft", items)))


class SafetyAndProgress(Base):
    def test_a_stopped_trace_is_not_a_safety_violation(self):
        result = self.named("stopped")
        self.assertEqual(result["safety"]["state"], "NO_VIOLATION_OBSERVED")
        self.assertEqual(result["safety"]["witnesses"], [])
        self.assertEqual(result["progress"]["state"], "NO_DECISION_OBSERVED")
        self.assertIn("CONSENSUS_QUORUM_UNAVAILABLE", result["progress"]["reason_codes"])

    def test_no_violation_is_only_about_this_trace(self):
        for name in ("raft-transition", "bft-decision", "ffg-finality"):
            result = self.named(name)
            self.assertIn("CONSENSUS_FINITE_TRACE", result["safety"]["reason_codes"])
            self.assertEqual(result["progress"]["liveness"], "NOT_ESTABLISHED")

    def test_a_witnessed_disagreement_keeps_its_events(self):
        result = self.named("applied-disagreement")
        self.assertEqual(result["safety"]["state"], "VIOLATION_WITNESSED")
        witness = result["safety"]["witnesses"][0]
        self.assertEqual((witness["values"], witness["positions"]), (["red", "blue"], [2, 3]))

    def test_two_leaders_in_one_term(self):
        items = [*elect("a", 1, "ab"), *elect("c", 1, "c")]
        result = events("raft", items)
        self.assertEqual(result["safety"]["witnesses"][0]["property"], "one leader per term")

    def test_a_crash_model_does_not_explain_contradictory_votes(self):
        result = events("raft", [*elect("a", 1, "ab"), *elect("c", 1, "bc")])
        self.assertEqual(result["safety"]["state"], "DISAGREEMENT_OUTSIDE_MODEL")
        self.assertEqual(result["faults"]["conflicting_voters"], ["b"])

    def test_values_that_were_not_recorded_leave_safety_open(self):
        result = events("raft", [ev("observed", "a", commit_index=1)])
        self.assertEqual(result["safety"]["state"], "UNRESOLVED")


class Votes(Base):
    def test_a_repeated_vote_counts_once(self):
        result = self.named("duplicate-votes")
        self.assertEqual(
            self.states(result, "vote"), ["COUNTED", "COUNTED", "REPEATED", "REPEATED"]
        )
        self.assertEqual(result["progress"]["state"], "NO_DECISION_OBSERVED")

    def test_votes_from_outside_do_not_count(self):
        result = events("tendermint", cast("abz", "red"), model=FOUR)
        self.assertEqual(self.states(result, "vote")[-1], "NOT_COUNTED")
        self.assertEqual(result["progress"]["state"], "NO_DECISION_OBSERVED")

    def test_votes_of_different_rounds_do_not_add_up(self):
        items = [*cast("ab", "red", epoch=0), *cast("cd", "red", epoch=1)]
        self.assertEqual(
            events("tendermint", items, model=FOUR)["progress"]["state"], "NO_DECISION_OBSERVED"
        )

    def test_preparation_is_not_decision(self):
        result = events("pbft", cast("abcd", "red", phase="PREPARE"), model=FOUR)
        self.assertEqual(result["finality"]["state"], "NOT_OBSERVED")

    def test_weight_and_not_head_count_decides(self):
        model = {"fault_model": "BYZANTINE"}
        model["initial_configuration"] = members("abc", a=5, b=2, c=2)
        for voters, state in (("bc", "NO_DECISION_OBSERVED"), ("ab", "DECISION_OBSERVED")):
            result = events("tendermint", cast(voters, "red"), model=model)
            self.assertEqual(result["progress"]["state"], state)

    def test_disagreement_beyond_the_fault_bound(self):
        result = self.named("bft-outside-model")
        self.assertEqual(result["safety"]["state"], "DISAGREEMENT_OUTSIDE_MODEL")
        self.assertIn("CONSENSUS_FAULT_BOUND_EXCEEDED", result["safety"]["reason_codes"])
        unknown = events(
            "tendermint",
            [*cast("abc", "red"), *cast("bcd", "blue")],
            model=FOUR | {"max_faulty": None},
        )
        self.assertEqual(unknown["safety"]["state"], "UNRESOLVED")
        self.assertIn("CONSENSUS_FAULT_BOUND_UNKNOWN", self.points(unknown))


class ReviewCases(Base):
    """Cases that an independent reading of the code brought up."""

    def test_applying_another_value_than_the_committed_one(self):
        base = [*elect("a", 1, "ab"), *replicate("a", 1, 1, "red", "b"), commit("a", 1, 1, "red")]
        applied = ev("applied", "b", index=1, value="blue")
        result = events("raft", [*base, applied])
        self.assertEqual(result["safety"]["state"], "VIOLATION_WITNESSED")
        self.assertEqual(result["safety"]["witnesses"][0]["reported_by"], ["a", "b"])
        voted = [*cast("abc", "x"), ev("applied", "d", index=1, value="y")]
        result = events("pbft", voted, model=FOUR)
        self.assertEqual(result["safety"]["state"], "VIOLATION_WITNESSED")

    def test_copies_of_another_entry_do_not_count(self):
        other = [
            ev("stored", n, index=1, entry_epoch=2, value="blue", configuration=members("abc"))
            for n in "bc"
        ]
        stated = ev("committed", "a", epoch=2, entry_epoch=2, index=1, value="red")
        result = events("raft", [*replicate("a", 1, 1, "red", ""), *other, stated])
        self.assertEqual(self.states(result, "committed"), ["UNRESOLVED"])
        same_term = ev("stored", "b", index=1, entry_epoch=1, value="blue")
        result = events(
            "raft", [*replicate("a", 1, 1, "red", ""), same_term, commit("a", 1, 1, "red")]
        )
        self.assertEqual(self.states(result, "committed"), ["NOT_SUPPORTED"])
        future = [*replicate("a", 3, 1, "red", "b"), commit("a", 2, 1, "red")]
        self.assertEqual(self.states(events("raft", future), "committed"), ["UNRESOLVED"])

    def test_the_order_of_a_double_vote_does_not_matter(self):
        double = [*cast("a", "x"), *cast("a", "y")]
        reports = [
            ev("committed", "a", epoch=0, index=1, value="y"),
            ev("committed", "b", epoch=0, index=1, value="x"),
        ]
        for model, state in (
            ({}, "DISAGREEMENT_OUTSIDE_MODEL"),
            ({"fault_model": "BYZANTINE"}, "UNRESOLVED"),
        ):
            for order in ([*double, *reports], [*reports, *double]):
                votes = [e | ({"phase": "ACCEPT"} if e["type"] == "vote" else {}) for e in order]
                result = events("paxos", votes, model=model, recording="PARTIAL")
                self.assertEqual(result["safety"]["state"], state)
                self.assertEqual(result["faults"]["conflicting_voters"], ["a"])
                if model:
                    self.assertIn("CONSENSUS_FAULT_MODEL_UNSUPPORTED", self.points(result))
        for order in ([*double, *reports], [*reports, *double]):
            supported = events("pbft", order, model=FOUR, recording="PARTIAL")
            self.assertEqual(supported["safety"]["state"], "NO_VIOLATION_OBSERVED")
            self.assertEqual(supported["faults"]["conflicting_voters"], ["a"])

    def test_missing_entries_could_change_the_members(self):
        late = [*replicate("a", 1, 5, "red", "b"), commit("a", 1, 5, "red")]
        result = events("raft", late, recording="PARTIAL")
        self.assertEqual(self.states(result, "committed"), ["UNRESOLVED"])
        self.assertIn("CONSENSUS_ENTRY_UNKNOWN", {p["code"] for p in result["unresolved"]})
        jump = [
            ev("snapshot", "a", index=10),
            *elect("a", 1, "ab"),
            *replicate("a", 1, 11, "red", "b"),
            commit("a", 1, 11, "red"),
        ]
        result = events("raft", jump)
        self.assertEqual(self.states(result, "leader"), ["UNRESOLVED"])
        self.assertEqual(self.states(result, "committed"), ["UNRESOLVED"])

    def test_finality_needs_a_model_that_holds(self):
        unknown = {"fault_model": None, "initial_configuration": members("abcd")}
        result = events("pbft", cast("abc", "x"), model=unknown)["finality"]
        self.assertEqual(result["state"], "UNRESOLVED")
        self.assertEqual(result["reason_codes"], ["CONSENSUS_FAULT_MODEL_UNKNOWN"])
        both = [*cast("abc", "x"), *cast("abc", "y")]
        result = events("pbft", both, model=FOUR)["finality"]
        self.assertEqual(result["state"], "UNRESOLVED")
        self.assertIn("CONSENSUS_DECISION_CONFLICT", result["reason_codes"])

    def test_a_double_vote_from_outside_changes_nothing(self):
        outside = [*cast("z", "x", phase="ACCEPT"), *cast("z", "y", phase="ACCEPT")]
        reports = [
            ev("committed", "a", epoch=0, index=1, value="x"),
            ev("committed", "b", epoch=0, index=1, value="y"),
        ]
        result = events("paxos", [*outside, *reports])
        self.assertEqual(result["safety"]["state"], "VIOLATION_WITNESSED")

    def test_each_receiver_of_a_broadcast_is_checked(self):
        items = [
            ev("sent", "a", message="m", to="b"),
            ev("sent", "a", message="m", to="c"),
            ev("received", "c", message="m"),
        ]
        missing = [
            p["needs"]
            for p in events("raft", items)["unresolved"]
            if p["code"] == "CONSENSUS_MESSAGE_NOT_OBSERVED"
        ]
        self.assertEqual(missing, ["what b received"])

    def test_a_removed_block_is_no_longer_included(self):
        items = [ev("included", "a", index=1, value="x"), ev("removed", "a", value="x")]
        self.assertEqual(events("nakamoto-work", items)["finality"]["state"], "NOT_DEFINED")

    def test_long_member_lists_fit_the_contract(self):
        names = [f"{'m' * 120}{n:03}" for n in range(40)]
        wide = {"initial_configuration": members("") | {"voters": names}}
        run_events = [*replicate(names[0], 1, 1, "red", ""), commit(names[0], 1, 1, "red")]
        result = events("raft", run_events, model=wide, recording="PARTIAL")
        self.assertEqual(self.states(result, "committed"), ["UNRESOLVED"])

    def test_members_need_names(self):
        self.assertReason(
            "CONSENSUS_CONFIGURATION_INVALID", explain_change, ["a", "b", ""], ["a", "b", "c", ""]
        )


class Finality(Base):
    def test_inclusion_alone_is_not_finality(self):
        result = self.named("included-only")
        self.assertEqual(result["finality"]["state"], "INCLUDED_ONLY")
        self.assertEqual(result["finality"]["reason_codes"], ["CONSENSUS_NOT_FINALITY"])
        self.assertEqual(result["finality"]["kind"], "PROBABILISTIC")
        ffg = traces.documents()["ffg-finality"]
        self.assertEqual(
            events("casper-ffg", ffg["events"][:4], model=FOUR)["finality"]["state"],
            "INCLUDED_ONLY",
        )

    def test_a_link_to_the_direct_child_finalizes(self):
        result = self.named("ffg-finality")
        self.assertEqual(result["finality"]["state"], "FINAL_UNDER_MODEL")
        self.assertEqual(result["finality"]["kind"], "ACCOUNTABLE")
        skipped = [*link("abc", 0, 1), *link("abc", 1, 3)]
        self.assertEqual(
            events("casper-ffg", skipped, model=FOUR)["finality"]["state"], "NOT_OBSERVED"
        )

    def test_an_unjustified_source_justifies_nothing(self):
        result = events("casper-ffg", link("abc", 2, 3), model=FOUR)
        self.assertIn("CONSENSUS_SOURCE_NOT_JUSTIFIED", result["timeline"][-1]["codes"])
        self.assertEqual(result["progress"]["state"], "NO_DECISION_OBSERVED")

    def test_double_and_surround_votes(self):
        for items in (
            [*link("a", 0, 1), *link("a", 0, 1, "other")],
            [*link("a", 0, 3), *link("a", 1, 2)],
            [*link("a", 1, 2), *link("a", 0, 3)],
        ):
            result = events("casper-ffg", items, model=FOUR)
            self.assertEqual(result["faults"]["conflicting_voters"], ["a"])

    def test_quorum_evidence_does_not_override_an_unsupported_fault_envelope(self):
        controls = (
            ("pbft-bound-supported", None),
            ("pbft-bound-unsupported", "CONSENSUS_FAULT_BOUND_UNSUPPORTED"),
            ("pbft-bound-missing", "CONSENSUS_FAULT_BOUND_UNKNOWN"),
            ("paxos-unsupported-fault-model", "CONSENSUS_FAULT_MODEL_UNSUPPORTED"),
            ("raft-unsupported-fault-model", "CONSENSUS_FAULT_MODEL_UNSUPPORTED"),
            ("ffg-bound-unsupported", "CONSENSUS_FAULT_BOUND_UNSUPPORTED"),
        )
        for name, reason in controls:
            with self.subTest(name):
                args = ("consensus", "analyze", str(FIXTURE / f"{name}.json"))
                code, result = oc_testing.run_cli(*args)
                validate(result, "v1/consensus/analysis.schema.json")
                self.assertEqual((code, result), oc_testing.run_cli(*args))
                self.assertEqual(result["progress"]["state"], "DECISION_OBSERVED")
                self.assertTrue(result["finality"]["positions"])
                self.assertEqual(result["faults"]["conflicting_voters"], [])
                self.assertEqual(result["faults"]["maximum_supported"], 1)
                if reason:
                    self.assertEqual(code, 4)
                    self.assertEqual(result["finality"]["state"], "UNRESOLVED")
                    self.assertEqual(result["safety"]["state"], "UNRESOLVED")
                    self.assertIn(reason, self.points(result))
                    self.assertEqual(result["finality"]["reason_codes"], [reason])
                else:
                    self.assertEqual(code, 0)
                    self.assertEqual(result["finality"]["state"], "FINAL_UNDER_MODEL")

    def test_weighted_fault_bound_is_strictly_less_than_one_third(self):
        configuration = members("abc", a=5, b=2, c=2)
        for bound, state in ((2, "FINAL_UNDER_MODEL"), (3, "UNRESOLVED")):
            result = events(
                "tendermint", cast("ab", "red"),
                model=FOUR | {"max_faulty": bound, "initial_configuration": configuration},
            )  # fmt: skip
            self.assertEqual(result["faults"]["maximum_supported"], 2)
            self.assertEqual(result["finality"]["state"], state)

    def test_fixed_membership_profile_abstains_when_observations_change_the_voters(self):
        report = ev("observed", "a", configuration=members("abcde"))
        result = events("pbft", [*cast("abc", "red"), report], model=FOUR)
        self.assertEqual(result["finality"]["state"], "UNRESOLVED")
        point = next(
            i for i in result["unresolved"] if i["code"] == "CONSENSUS_MEMBERSHIP_UNSUPPORTED"
        )
        self.assertEqual(point["position"], 3)

    def test_checkpoint_progress_uses_an_inclusive_two_thirds_quorum(self):
        model = FOUR | {"max_faulty": 0, "initial_configuration": members("abc")}
        with_two = events("casper-ffg", [ev("down", "a")], model=model)
        with_one = events("casper-ffg", [ev("down", "a"), ev("down", "b")], model=model)
        self.assertNotIn("CONSENSUS_QUORUM_UNAVAILABLE", with_two["progress"]["reason_codes"])
        self.assertIn("CONSENSUS_QUORUM_UNAVAILABLE", with_one["progress"]["reason_codes"])


class Recordings(Base):
    def setUp(self):
        self.data, source = traces.recording()
        self.source = SourceRef.from_dict(source)

    def test_the_waiting_set_is_named(self):
        result = run(read("raft-handover", self.data, self.source, "0"))
        waiting = [r for r in result["timeline"] if r["state"] == "WAITING"]
        self.assertEqual(len(waiting), 1)
        self.assertEqual(waiting[0]["quorum"]["groups"][1]["missing"], ["d", "e"])
        self.assertEqual(result["safety"]["state"], "UNRESOLVED")
        self.assertEqual(result["conformance"], "NOT_ASSESSED")

    def test_changed_or_unknown_recordings_are_refused(self):
        self.assertReason(
            "DIGEST_MISMATCH", read, "raft-handover", self.data + b" ", self.source, "0"
        )
        for adapter, case in (
            ("raft-handover", "7"),
            ("raft-handover", "x"),
            ("ffg-finality", "a"),
        ):
            self.assertReason(
                "CONSENSUS_RECORDING_UNREADABLE", read, adapter, self.data, self.source, case
            )

    def test_cli(self):
        folder = FIXTURE / "recording"
        code, document = oc_testing.run_cli(
            "consensus", "convert", "raft-handover", str(folder),
            "--source", str(folder / "source.json"), "--case", "0",
        )  # fmt: skip
        self.assertEqual(code, 0)
        self.assertEqual(document["provenance"]["implementation_version"], "v0.0.1")
        self.assertEqual(document["provenance"]["source"]["revision"], self.source.revision)
        result = run(document)
        self.assertEqual(result["timeline"][0]["source_pointer"], "/cases/0/frames/0/node_groups/0")
        self.assertEqual(
            result["timeline"][0]["event_digest"],
            digest_object("consensus.event", document["events"][0]),
        )

    def test_git_conversion_uses_the_pinned_blob(self):
        root = self.tempdir()
        executable = shutil.which("git")
        self.assertIsNotNone(executable)

        def git(*args):
            return (
                subprocess.check_output(
                    [
                        executable,
                        "-C",
                        str(root),
                        "-c",
                        "user.name=Fixture",
                        "-c",
                        "user.email=fixture@example.invalid",
                        *args,
                    ],
                )
                .decode()
                .strip()
            )

        git("init", "--quiet")
        (root / self.source.path).write_bytes(self.data)
        git("add", self.source.path)
        git("commit", "--quiet", "-m", "Synthetic recording")
        source = self.source.to_dict() | {"revision": f"git:{git('rev-parse', 'HEAD')}"}
        (root / self.source.path).write_bytes(b"{}")
        ref = root / "source.json"
        ref.write_text(pretty(source))
        args = ("consensus", "convert", "raft-handover", str(root), "--source", str(ref),
                "--case", "0")  # fmt: skip
        code, result = oc_testing.run_cli(*args)
        self.assertEqual(code, 0)
        self.assertEqual(result["provenance"]["source"]["revision"], source["revision"])
        ref.write_text(pretty(source | {"revision": "git:" + "0" * 40}))
        code, error = oc_testing.run_cli(*args)
        self.assertEqual(code, 3)
        self.assertEqual(error["error"]["code"], "ENGINEERING_REPOSITORY_UNAVAILABLE")


class Contract(Base):
    def test_refused_traces(self):
        good = traces.documents()["raft-transition"]
        recorded = good["provenance"] | {"kind": "RECORDED"}
        for code, document in {
            "CONSENSUS_PROFILE_UNKNOWN": good | {"profile": "invented"},
            "CONSENSUS_PROVENANCE_INVALID": good | {"provenance": recorded},
            "UNSUPPORTED_VERSION": good | {"schema_version": "2.0"},
            "SCHEMA_INVALID": good | {"extra": 1},
        }.items():
            with self.subTest(code):
                self.assertReason(code, Trace.from_dict, document)

    def test_refused_events(self):
        for name, profile, items in (
            ("missing member", "raft", [ev("leader", "a")]),
            ("extra member", "raft", [ev("down", "a", index=1)]),
            ("backwards time", "raft", [ev("down", "a", at=5), ev("down", "b", at=4)]),
            ("backwards link", "casper-ffg", link("a", 3, 2)),
            ("wrong family", "nakamoto-work", [ev("leader", "a", epoch=1)]),
            ("wrong phase", "raft", cast("a", "red")),
        ):
            with self.subTest(name):
                self.assertReason("CONSENSUS_EVENT_INVALID", events, profile, items)

    def test_refused_configurations(self):
        for bad in (members("abc", learners="a"), members("abc", a=1)):
            self.assertReason(
                "CONSENSUS_CONFIGURATION_INVALID",
                events, "raft", [], model={"initial_configuration": bad},
            )  # fmt: skip

    def test_guarantees_carry_versioned_locators(self):
        for name in PROFILES:
            with self.subTest(name):
                for row in events(name, [])["guarantees"]:
                    cited = row["statement"]["citations"]
                    self.assertTrue(cited or row["reason_codes"])
                    for citation, bound_source in zip(cited, row["sources"], strict=True):
                        source = SourceRef.from_dict(bound_source["source"])
                        self.assertEqual(source.source_id, citation["source_id"])
                        self.assertEqual(bound_source["locator"], citation["locator"])
                        self.assertEqual(
                            source.revision,
                            catalog().sources.entries[source.source_id].source.revision,
                        )
                    if row["evidence"] != "PRIMARY":
                        self.assertIn("CONSENSUS_GUARANTEE_WITHOUT_PRIMARY", row["reason_codes"])
        self.assertGreaterEqual(len(protocol_index(catalog())), 20)

    def test_protocol_comparison_keeps_the_profile_and_published_description_apart(self):
        first = oc_testing.run_cli("consensus", "compare", "raft-joint", "etcd-raft")
        self.assertEqual(first[0], 0)
        self.assertEqual(
            first, oc_testing.run_cli("consensus", "compare", "raft-joint", "etcd-raft")
        )
        comparison = first[1]
        validate(comparison, "v1/consensus/comparison.schema.json")
        self.assertEqual(
            [
                side["trace_profile"]["membership_takes_effect"]
                for side in comparison["protocols"].values()
            ],
            ["STORED", "APPLIED"],
        )
        found = compare_protocols(catalog(), "hotstuff", "pbft")
        self.assertIsNone(found["protocols"]["left"]["trace_profile"])
        self.assertIn("cost", {row["facet"] for row in found["assumption_delta"]["facets"]})
        self.assertTrue(found["sources"])
