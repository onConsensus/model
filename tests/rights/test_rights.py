import copy
import itertools
import unittest
from typing import Any

from oc.core.canonical import digest_bytes
from oc.core.contracts import Locator, SourceRef
from oc.core.interfaces import Action, RightsEvaluator, RightsResult
from oc.core.schema import validate
from oc.review.ledger import ReviewLedger
from oc.rights.lineage import descendants
from oc.rights.patterns import matches
from oc.rights.policy import (
    Evaluation,
    RightsPolicy,
    grant_subject,
    instrument_subject,
    lift_subject,
)
from oc.rights.reasons import RightsReason as R
from oc_testing import FIXTURES, Case, read_tree, run_cli
from rights import website
from rights.website import AS_OF, OWNER, REPOSITORY, source

ALLOW, DENY, UNKNOWN = RightsResult.ALLOW, RightsResult.DENY, RightsResult.UNKNOWN
EVIDENCE = "methodology/evidence/" + "a" * 40
RESULT = "methodology/experiment-raft-prevote/result.json"
POST = "_posts/2026-04-30-coordination-disclosure-window.md"
ESSAY = "_posts/2026-12-04-what-a-quorum-certificate-proves.md"


def lines(first: int, last: int, digest: str | None = None) -> Locator:
    return Locator(first, last, digest or digest_bytes(b"synthetic lines"))


class Policy(Case):
    """`ask` evaluates against the proposed policy with invented confirmations."""

    def setUp(self) -> None:
        self.document: dict[str, Any] = copy.deepcopy(website.policy())
        self.ledger = website.confirmations(self.document)
        self.scope = self.document["scopes"][0]

    def confirm(self, kind: str, subject: str, at: str = "2026-01-06T00:00:00Z") -> None:
        self.ledger.decide(
            "fixture-owner",
            kind,
            at,
            receipt_id=f"receipt-{len(self.ledger.document['entries'])}",
            subject_digest=subject,
        )

    def ask(
        self,
        path: str,
        action: Action = Action.RETRIEVE_LOCAL,
        *,
        span: Locator | None = None,
        audience: str = "operator",
        as_of: str = AS_OF,
        confirmed: bool = True,
        **changes: Any,
    ) -> Evaluation:
        reviews = ReviewLedger(self.ledger.document) if confirmed else None
        policy = RightsPolicy(self.document, reviews)
        self.assertIsInstance(policy, RightsEvaluator)
        subject = SourceRef.from_dict(source(path, **changes))
        return policy.explain(subject, span, action, audience, as_of, policy.revision)

    def assertRights(self, found: Evaluation, result: RightsResult, *reasons: R) -> None:
        self.assertEqual((found.result, set(found.reasons)), (result, set(reasons)))

    def grant(self, path: str, holder: str = OWNER, **changes: Any) -> dict[str, Any]:
        target = source(path)
        instrument_id = (
            "dataset-terms" if path.endswith(".csv") else
            "cc-by-sa-4.0" if path.endswith(".md") else "cc0-1.0"
        )  # fmt: skip
        instrument = next(
            item for item in self.document["instruments"] if item["instrument_id"] == instrument_id
        )
        grant = {
            "grant_id": "synthetic-grant",
            "holder": holder,
            "authority_ref": "fixture-owner",
            "clause": "synthetic letter, item 1",
            "digests": [target["digest"]],
            "instrument_digest": instrument_subject(instrument),
            "source_scope": {key: target[key] for key in ("repository", "revision", "path")},
            "actions": ["train"],
            "audiences": ["operator"],
            "valid_from": "2026-01-01T00:00:00Z",
            "expires": "2026-02-01T00:00:00Z",
        } | changes
        self.document["grants"].append(grant)
        return grant


class Boundaries(Policy):
    def test_nothing_is_allowed_before_the_owner_confirms(self) -> None:
        for path, action in itertools.product((RESULT, ESSAY, "scripts/x.py"), Action):
            with self.subTest(path=path, action=action):
                self.assertIsNot(self.ask(path, action, confirmed=False).result, ALLOW)
        self.assertRights(self.ask(RESULT, confirmed=False), UNKNOWN, R.RIGHTS_NOT_CONFIRMED)

    def test_licence_split(self) -> None:
        by_sa, mit, cc0 = "LICENSE-CONTENT", "LICENSE-CODE", "LICENSE-DATA"
        for path, texts in (
            (ESSAY, {by_sa}),
            ("scripts/experiment_evidence.py", {mit}),
            (RESULT, {cc0}),
            (f"{EVIDENCE}/results/experiment-raft-prevote/result.json", {cc0}),
            (f"{EVIDENCE}/receipt.json", {cc0}),
            ("methodology/exploratory/pilot/README.md", {by_sa}),
            ("_layouts/post.html", {by_sa, mit}),
            ("_data/research_revisions.yml", {by_sa, mit}),
            ("methodology/experiment-raft-prevote/protocol/v1.json", {by_sa, mit}),
            # Copies in inputs/ keep the terms of the file they copy.
            (f"{EVIDENCE}/inputs/scripts/experiment_evidence.py", {mit}),
            (f"{EVIDENCE}/inputs/methodology/README.md", {by_sa}),
            (f"{EVIDENCE}/inputs/_layouts/post.html", {by_sa, mit}),
        ):
            with self.subTest(path=path):
                found = self.ask(path, Action.REDISTRIBUTE)
                self.assertRights(found, ALLOW)
                cited = {c.split("; ")[-1] for c in found.clauses}
                self.assertEqual(cited, texts)
                self.assertEqual("SHARE_ALIKE" in found.obligations, by_sa in texts)
                self.assertEqual("INCLUDE_NOTICE" in found.obligations, mit in texts)

    def test_material_with_its_own_or_no_known_terms(self) -> None:
        for path in (
            "_third_party/go/module.zip",
            "methodology/experiment-penguin-islands/penguins.csv",
            f"{EVIDENCE}/inputs/methodology/experiment-penguin-islands/penguins.csv",
            "methodology/folding-schemes-without-romance/result.json",
        ):
            self.assertRights(self.ask(path), UNKNOWN, R.RIGHTS_HOLDER_UNKNOWN)
        self.assertRights(self.ask("audio/episode.mp3"), UNKNOWN, R.RIGHTS_NO_RULE)

    def test_marks(self) -> None:
        self.assertRights(self.ask("images/logo.svg"), ALLOW)
        found = self.ask("images/logo.svg", Action.COMMERCIAL_REUSE)
        self.assertRights(found, DENY, R.RIGHTS_REFUSED)
        self.assertEqual(found.obligations, ())

    def test_each_action_is_separate(self) -> None:
        self.assertRights(self.ask(RESULT, Action.RETRIEVE_LOCAL), ALLOW)
        self.assertRights(self.ask(RESULT, Action.REDISTRIBUTE), ALLOW)
        self.assertRights(self.ask(RESULT, Action.TRAIN), UNKNOWN, R.RIGHTS_NOT_STATED)
        self.assertRights(self.ask(ESSAY, Action.EMBED), UNKNOWN, R.RIGHTS_NOT_STATED)
        # Taking one permission away changes no other.
        document = copy.deepcopy(self.document)
        for item in document["instruments"]:
            item["permits"].pop("index", None)
        self.document, self.ledger = document, website.confirmations(document)
        self.assertRights(self.ask(RESULT, Action.INDEX), UNKNOWN, R.RIGHTS_NOT_STATED)
        self.assertRights(self.ask(RESULT, Action.STORE), ALLOW)

    def test_overlapping_rules_are_not_resolved_by_order(self) -> None:
        extra = website.rule("extra", [RESULT], "mit")
        for rules in ([extra, *website.RULES], [*website.RULES, extra]):
            self.scope["rules"] = rules
            self.assertRights(self.ask(RESULT), UNKNOWN, R.RIGHTS_RULE_AMBIGUOUS)

    def test_changed_terms_need_a_new_confirmation(self) -> None:
        self.document["instruments"][2]["permits"]["train"] = "ALLOW"
        self.assertRights(self.ask(RESULT), UNKNOWN, R.RIGHTS_NOT_CONFIRMED)


class Spans(Policy):
    TEMPLATE = "_layouts/post.html"

    def setUp(self) -> None:
        super().setUp()
        self.scope["spans"] = [
            {
                "path": self.TEMPLATE,
                "digest": source(self.TEMPLATE)["digest"],
                "start_line": first,
                "end_line": last,
                "instruments": [name],
            }
            for first, last, name in ((1, 10, "mit"), (11, 20, "cc-by-sa-4.0"), (30, 30, "marks"))
        ]

    def test_a_span_overrides_the_file(self) -> None:
        embed = Action.EMBED
        self.assertRights(self.ask(self.TEMPLATE, embed, span=lines(2, 10)), ALLOW)
        for first, last in ((11, 11), (10, 11), (1, 40), (21, 21)):
            found = self.ask(self.TEMPLATE, embed, span=lines(first, last))
            self.assertRights(found, UNKNOWN, R.RIGHTS_NOT_STATED)
        self.assertEqual(
            self.ask(self.TEMPLATE, span=lines(5, 15)).clauses,
            ("LICENSE item 1; LICENSE-CONTENT", "LICENSE item 2; LICENSE-CODE"),
        )

    def test_the_strictest_part_decides_for_the_whole(self) -> None:
        sell = Action.COMMERCIAL_REUSE
        self.assertRights(self.ask(self.TEMPLATE, sell), DENY, R.RIGHTS_REFUSED)
        self.assertRights(self.ask(self.TEMPLATE, sell, span=lines(21, 29)), ALLOW)
        self.assertRights(self.ask(self.TEMPLATE, sell, span=lines(29, 30)), DENY, R.RIGHTS_REFUSED)

    def test_a_changed_file_has_no_line_map(self) -> None:
        found = self.ask(self.TEMPLATE, span=lines(2, 3), digest=digest_bytes(b"edited"))
        self.assertRights(found, UNKNOWN, R.RIGHTS_SPAN_STALE)


class Exclusions(Policy):
    LATER = "2026-12-20T00:00:00Z"

    def test_embargo_covers_every_action_audience_and_copy(self) -> None:
        for action in Action:
            self.assertRights(self.ask(POST, action), DENY, R.RIGHTS_EMBARGOED)
        self.assertRights(self.ask(POST, audience="editor"), DENY, R.RIGHTS_EMBARGOED)
        self.assertRights(self.ask(f"{EVIDENCE}/inputs/{POST}"), DENY, R.RIGHTS_EMBARGOED)
        sealed = self.document["embargoes"][0]["digests"][0]
        self.assertRights(self.ask(ESSAY, digest=sealed), DENY, R.RIGHTS_EMBARGOED)
        self.assertRights(self.ask(ESSAY, span=lines(1, 2, sealed)), ALLOW)

    def test_the_date_alone_does_not_lift_an_embargo(self) -> None:
        found = self.ask(POST, as_of=self.LATER)
        self.assertRights(found, UNKNOWN, R.RIGHTS_LIFT_NOT_CONFIRMED)
        subject = lift_subject(self.document["embargoes"][0])
        self.confirm("embargo_lift", subject, "2026-12-01T00:00:00Z")
        found = self.ask(POST, as_of=self.LATER)
        self.assertRights(found, UNKNOWN, R.RIGHTS_LIFT_NOT_CONFIRMED)
        self.confirm("embargo_lift", subject, "2026-12-15T14:00:00Z")
        self.assertRights(self.ask(POST, as_of=self.LATER), ALLOW)
        self.assertRights(self.ask(POST, as_of=AS_OF), DENY, R.RIGHTS_EMBARGOED)

    def test_withdrawal_applies_at_every_time(self) -> None:
        self.document["withdrawals"].append(
            {
                "withdrawal_id": "synthetic-withdrawal",
                "repository": REPOSITORY,
                "paths": [],
                "digests": [source(RESULT)["digest"]],
                "digest_scope": "whole_source",
                "grants": [],
                "reason_code": "HOLDER_REQUEST",
            }
        )
        for as_of in ("2020-01-01T00:00:00Z", AS_OF, self.LATER):
            self.assertRights(self.ask(RESULT, as_of=as_of), DENY, R.RIGHTS_WITHDRAWN)

    def test_grant_is_purpose_specific_and_expires(self) -> None:
        grant = self.grant(RESULT)
        self.assertRights(
            self.ask(RESULT, Action.TRAIN),
            UNKNOWN,
            R.RIGHTS_NOT_STATED,
            R.RIGHTS_GRANT_NOT_CONFIRMED,
        )
        self.confirm("rights_grant", grant_subject(grant))
        found = self.ask(RESULT, Action.TRAIN)
        self.assertRights(found, ALLOW)
        self.assertEqual(found.expires, grant["expires"])
        for changed in (
            self.ask(RESULT, Action.TRAIN, audience="editor"),
            self.ask(RESULT, Action.TRAIN, digest=digest_bytes(b"edited")),
            self.ask("methodology/experiment-other/result.json", Action.TRAIN),
        ):
            self.assertRights(changed, UNKNOWN, R.RIGHTS_NOT_STATED)
        self.assertRights(
            self.ask(RESULT, Action.TRAIN, as_of=grant["expires"]),
            UNKNOWN,
            R.RIGHTS_NOT_STATED,
            R.RIGHTS_GRANT_EXPIRED,
        )

    def test_revoked_grant(self) -> None:
        self.confirm("rights_grant", grant_subject(self.grant(RESULT)))
        self.document["withdrawals"].append(
            {
                "withdrawal_id": "revocation",
                "repository": REPOSITORY,
                "paths": [],
                "digests": [],
                "grants": ["synthetic-grant"],
                "reason_code": "HOLDER_REQUEST",
            }
        )
        self.assertRights(
            self.ask(RESULT, Action.TRAIN), UNKNOWN, R.RIGHTS_NOT_STATED, R.RIGHTS_GRANT_REVOKED
        )
        self.assertRights(self.ask(RESULT), ALLOW)

    def test_only_the_holder_can_grant(self) -> None:
        self.confirm("rights_grant", grant_subject(self.grant(RESULT, holder="Someone else")))
        self.assertRights(self.ask(RESULT, Action.TRAIN), UNKNOWN, R.RIGHTS_NOT_STATED)
        dataset = "methodology/experiment-penguin-islands/penguins.csv"
        self.confirm("rights_grant", grant_subject(self.grant(dataset, grant_id="second")))
        self.assertRights(self.ask(dataset, Action.TRAIN), UNKNOWN, R.RIGHTS_HOLDER_UNKNOWN)

    def test_a_grant_does_not_lift_an_embargo(self) -> None:
        grant = self.grant(POST, actions=["retrieve_local"])
        self.confirm("rights_grant", grant_subject(grant))
        self.assertRights(self.ask(POST), DENY, R.RIGHTS_EMBARGOED)

    def test_backdating_does_not_revive_a_grant(self) -> None:
        grant = self.grant(
            RESULT, valid_from="2025-01-01T00:00:00Z", expires="2025-06-01T00:00:00Z"
        )
        self.confirm("rights_grant", grant_subject(grant))
        found = self.ask(RESULT, Action.TRAIN, as_of="2025-03-01T00:00:00Z")
        self.assertRights(found, UNKNOWN, R.RIGHTS_POLICY_NOT_YET_VALID)
        self.assertEqual(found.effective_at, website.ISSUED)


class Context(Policy):
    def test_unknown_context(self) -> None:
        other = "git:" + "b" * 40
        for reason, changes in (
            (R.RIGHTS_REVISION_UNCOVERED, {"revision": other}),
            (R.RIGHTS_REVISION_UNCOVERED, {"repository": "someone/fork"}),
            (R.RIGHTS_AUDIENCE_UNKNOWN, {"audience": "visitor"}),
            (R.RIGHTS_POLICY_EXPIRED, {"as_of": website.VALID_UNTIL}),
        ):
            with self.subTest(reason=reason):
                self.assertRights(self.ask(RESULT, **changes), UNKNOWN, reason)
        found = self.ask(RESULT, project="another-project")
        self.assertRights(found, DENY, R.RIGHTS_OTHER_PROJECT)

    def test_another_policy_revision(self) -> None:
        policy = RightsPolicy(self.document, ReviewLedger(self.ledger.document))
        subject = SourceRef.from_dict(source(RESULT))
        stale = digest_bytes(b"older policy")
        decision = policy.evaluate(subject, None, Action.STORE, "operator", AS_OF, stale)
        self.assertIs(decision.result, UNKNOWN)
        self.assertEqual(decision.policy_revision, policy.revision)

    def test_private_material(self) -> None:
        self.assertRights(self.ask(RESULT, sensitivity="internal"), DENY, R.RIGHTS_SENSITIVITY)
        self.assertRights(self.ask(RESULT, sensitivity="internal", audience="editor"), ALLOW)
        # The caller cannot declare private material public.
        self.scope["min_sensitivity"] = "restricted"
        self.assertRights(self.ask(RESULT), DENY, R.RIGHTS_SENSITIVITY)
        hosted = Action.TRANSFER_HOSTED
        found = self.ask(RESULT, hosted, audience="editor")
        self.assertRights(found, DENY, R.RIGHTS_HOSTED_NOT_PUBLIC)
        self.confirm(
            "rights_grant",
            grant_subject(self.grant(RESULT, actions=[hosted.value], audiences=["editor"])),
        )
        self.assertRights(self.ask(RESULT, hosted, audience="editor"), ALLOW)

    def test_decision_is_deterministic_and_names_no_path(self) -> None:
        first, second = self.ask(POST), self.ask(POST)
        self.assertEqual(first.to_dict(), second.to_dict())
        self.assertNotIn("coordination", str(first.to_dict()))
        self.assertNotEqual(first.digest, self.ask(ESSAY).digest)

    def test_invalid_policies(self) -> None:
        def changed(change: Any) -> dict[str, Any]:
            document = copy.deepcopy(self.document)
            change(document)
            return document

        def withdraw(**target: Any) -> dict[str, Any]:
            base = {"repository": REPOSITORY, "paths": [], "digests": [], "grants": []}
            return base | {"withdrawal_id": "w", "reason_code": "X"} | target

        for change in (
            lambda d: d.update(valid_until=d["issued_at"]),
            lambda d: d["scopes"].append(d["scopes"][0]),
            lambda d: d["instruments"].append(d["instruments"][0]),
            lambda d: d["scopes"][0]["rules"][0].update(instruments=["missing"]),
            lambda d: d["scopes"][0]["rules"][0].update(copy_depth=1),
            lambda d: d["withdrawals"].append(withdraw(grants=["misspelt"])),
            lambda d: d["withdrawals"].append(withdraw()),
        ):
            self.assertReason(R.RIGHTS_POLICY_INVALID, RightsPolicy, changed(change))


class Helpers(Case):
    def test_patterns(self) -> None:
        for pattern, path, expected in (
            ("**/*.md", "a.md", True),
            ("**/*.md", "a/b/c.md", True),
            ("a/**", "a/b/c", True),
            ("a/**", "a", False),
            ("a/*/c", "a/b/c", True),
            ("a/*/c", "a/b/b/c", False),
            ("a/**/c", "a/c", True),
            ("a.b", "aXb", False),
            ("**/*.md", "a.md\n", False),
        ):
            self.assertEqual(matches(path, [pattern]), expected, (pattern, path))

    def test_descendants(self) -> None:
        parents = {"b": ["a"], "c": ["b", "x"], "d": ["y"], "a": ["c"]}
        self.assertEqual(descendants(parents, ["a"]), {"b", "c"})
        self.assertEqual(descendants(parents, ["y"]), {"d"})
        self.assertEqual(descendants(parents, ["d"]), frozenset())


class CommandLine(Case):
    def test_committed_fixtures(self) -> None:
        for name, files in website.committed().items():
            self.assertEqual(read_tree(FIXTURES / "rights" / name), files)

    def test_rights(self) -> None:
        root = FIXTURES / "rights" / "website"
        reviews = ("--reviews", str(root / "reviews.json"))
        for name, extra, expected in (
            ("allowed", reviews, (0, "ALLOW")),
            ("allowed", (), (4, "UNKNOWN")),
            ("training", reviews, (4, "UNKNOWN")),
            ("embargoed", reviews, (5, "DENY")),
        ):
            arguments = ("rights", str(root / "policy.json"), str(root / f"{name}.json"), *extra)
            code, output = run_cli(*arguments)
            self.assertEqual((code, output["result"]), expected)
            validate(output, "v1/rights/evaluation.schema.json")
            self.assertEqual(run_cli(*arguments), (code, output))


if __name__ == "__main__":
    unittest.main()
