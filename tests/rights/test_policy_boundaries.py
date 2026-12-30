from oc.core.canonical import digest_bytes, load_file, pretty
from oc.core.contracts import Locator, SourceRef
from oc.core.interfaces import Action
from oc.review.ledger import ReviewLedger
from oc.rights.policy import RightsPolicy, grant_subject, lift_subject
from oc.rights.reasons import RightsReason as R
from oc_testing import FIXTURES, Case, run_cli
from rights.test_rights import ALLOW, DENY, EVIDENCE, POST, RESULT, UNKNOWN, Policy, lines
from rights.website import AS_OF, REPOSITORY, source


class SpanBoundaries(Policy):
    def test_copy_spans_add_restrictions_without_relaxing_the_original(self) -> None:
        original = "_layouts/post.html"
        copied = f"{EVIDENCE}/inputs/{original}"
        source_digest = source(original)["digest"]
        self.scope["spans"] = [
            {"path": original, "digest": source_digest, "start_line": 5, "end_line": 6,
             "instruments": ["marks"]},
            {"path": copied, "digest": source_digest, "start_line": 6, "end_line": 8,
             "instruments": ["cc-by-sa-4.0"]},
            {"path": copied, "digest": source_digest, "start_line": 10, "end_line": 12,
             "instruments": ["marks"]},
        ]  # fmt: skip
        use = Action.COMMERCIAL_REUSE
        for line in (5, 6, 10, 12):
            self.assertRights(
                self.ask(copied, use, span=lines(line, line), digest=source_digest),
                DENY,
                R.RIGHTS_REFUSED,
            )
        self.assertRights(self.ask(copied, use, span=lines(7, 9), digest=source_digest), ALLOW)
        self.assertRights(self.ask(copied, use, digest=source_digest), DENY, R.RIGHTS_REFUSED)
        self.assertRights(self.ask(original, use, span=lines(10, 11)), ALLOW)
        self.assertRights(self.ask(copied, use, span=lines(7, 8)), UNKNOWN, R.RIGHTS_SPAN_STALE)

    def test_line_withdrawal_denies_every_overlap_and_the_whole_source(self) -> None:
        source_digest = source(RESULT)["digest"]
        self.document["withdrawals"].append({
            "withdrawal_id": "fixture-withdrawal", "repository": REPOSITORY, "paths": [],
            "digests": [], "grants": [], "reason_code": "HOLDER_REQUEST",
            "spans": [{"source_digest": source_digest, "start_line": 5, "end_line": 6}],
        })  # fmt: skip
        for span in (None, lines(4, 7), lines(1, 20), lines(5, 6), lines(6, 10)):
            with self.subTest(span=span):
                self.assertRights(self.ask(RESULT, span=span), DENY, R.RIGHTS_WITHDRAWN)
                copied = f"{EVIDENCE}/inputs/{RESULT}"
                self.assertRights(
                    self.ask(copied, span=span, digest=source_digest),
                    DENY,
                    R.RIGHTS_WITHDRAWN,
                )
        self.assertRights(self.ask(RESULT, span=lines(1, 4)), ALLOW)
        self.assertRights(self.ask(RESULT, span=lines(7, 20)), ALLOW)
        self.assertEqual(RightsPolicy(self.document).withdrawn_digests(), {source_digest})

    def test_bare_exclusion_digest_is_refused_and_malformed_span_abstains(self) -> None:
        span_digest = digest_bytes(b"synthetic withheld lines")
        malformed = self.document["embargoes"][0]
        malformed["digests"] = [span_digest]
        del malformed["digest_scope"]
        self.assertReason(R.RIGHTS_POLICY_INVALID, RightsPolicy, self.document)
        malformed["digest_scope"] = "whole_source"
        self.assertRights(
            self.ask(RESULT, span=Locator(4, 2, span_digest)), UNKNOWN, R.RIGHTS_SPAN_INVALID
        )


class Authorization(Policy):
    def test_another_release_owner_cannot_grant_or_lift(self) -> None:
        grant = self.grant(RESULT)
        embargo = self.document["embargoes"][0]
        self.ledger.person("other-owner", "release_owner", at="2026-01-06T00:00:00Z")
        self.ledger.decide(
            "other-owner",
            "rights_grant",
            "2026-01-07T00:00:00Z",
            subject_digest=grant_subject(grant),
        )
        self.ledger.decide(
            "other-owner",
            "embargo_lift",
            "2026-12-16T00:00:00Z",
            subject_digest=lift_subject(embargo),
        )
        self.assertRights(
            self.ask(RESULT, Action.TRAIN),
            UNKNOWN,
            R.RIGHTS_NOT_STATED,
            R.RIGHTS_GRANT_NOT_CONFIRMED,
        )
        self.assertRights(
            self.ask(POST, as_of="2026-12-20T00:00:00Z"),
            UNKNOWN,
            R.RIGHTS_LIFT_NOT_CONFIRMED,
        )

    def test_unbound_grant_is_not_an_authorization(self) -> None:
        grant = self.grant(RESULT)
        del grant["authority_ref"]
        self.confirm("rights_grant", grant_subject(grant))
        self.assertRights(
            self.ask(RESULT, Action.TRAIN),
            UNKNOWN,
            R.RIGHTS_NOT_STATED,
            R.RIGHTS_GRANT_AUTHORITY_UNKNOWN,
        )

    def test_clear_owner_withdrawal_revokes_the_grant(self) -> None:
        grant = self.grant(RESULT)
        subject = grant_subject(grant)
        self.confirm("rights_grant", subject)
        self.assertRights(self.ask(RESULT, Action.TRAIN), ALLOW)
        self.ledger.decide(
            "fixture-owner",
            "rights_grant",
            "2026-01-11T00:00:00Z",
            outcome="WITHDRAW",
            subject_digest=subject,
        )
        self.assertRights(
            self.ask(RESULT, Action.TRAIN),
            UNKNOWN,
            R.RIGHTS_NOT_STATED,
            R.RIGHTS_GRANT_NOT_CONFIRMED,
        )

    def test_digest_pinned_policy_is_a_snapshot_of_the_input(self) -> None:
        policy = RightsPolicy(self.document, ReviewLedger(self.ledger.document))
        subject = SourceRef.from_dict(source(POST))
        self.document["embargoes"].clear()
        result = policy.explain(
            subject, None, Action.RETRIEVE_LOCAL, "operator", AS_OF, policy.revision
        )
        self.assertRights(result, DENY, R.RIGHTS_EMBARGOED)


class CommandLine(Case):
    def test_expected_policy_digest_and_ledger_head(self) -> None:
        fixture = FIXTURES / "rights" / "website"
        query = self.tempdir() / "query.json"
        query.write_text(
            pretty(
                load_file(fixture / "allowed.json")
                | {
                    "policy_revision": digest_bytes(b"an older policy"),
                }
            )
        )
        args = (
            "rights",
            str(fixture / "policy.json"),
            str(query),
            "--reviews",
            str(fixture / "reviews.json"),
        )
        code, result = run_cli(*args)
        self.assertEqual((code, result["reason_codes"]), (4, [R.RIGHTS_POLICY_MISMATCH]))
        code, result = run_cli(*args, "--review-head", digest_bytes(b"a different ledger"))
        self.assertEqual((code, result["error"]["code"]), (3, "REVIEW_LOG_BROKEN"))
