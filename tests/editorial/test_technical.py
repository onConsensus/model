import json
from typing import Any

from corrections.chain import NODES, event, link, node, record
from editorial.desk import AS_OF, DRAFT, dossier, piece, proposed
from editorial.test_editorial import Base
from factcheck.dossier_cases import ARTICLE, files
from oc.core.canonical import digest_bytes
from oc.core.offline import DirectoryResolver, SnapshotPolicy
from oc.corrections.log import Record
from oc.corrections.state import Timeline
from oc.editorial.report import render, review
from oc.factcheck.dossier import dossier as technical_dossier
from oc.factcheck.facts import Evidence
from oc_testing import write_tree


class TechnicalReview(Base):
    def audit(self, content: bytes = ARTICLE) -> dict[str, Any]:
        bundle = files(content)
        folder = self.tempdir()
        write_tree(folder, bundle)
        rights = SnapshotPolicy.load(folder / "policy.json")
        reader = Evidence(DirectoryResolver(folder), rights, rights.revision, AS_OF)
        return technical_dossier(content, json.loads(bundle["request.json"]), reader)

    def test_dossier_is_authority_neutral_and_readable(self) -> None:
        article = b"---\nauthor: ada\n---\n" + ARTICLE.split(b"---\n", 2)[2]
        clean = self.audit(article)
        draft = article.decode()
        report = review(article, "draft.md", proposed(draft), self.desk, AS_OF, dossier(draft),
                        technical=clean)  # fmt: skip
        self.assertEqual(self.stage(report, "technical_review"), ("open", ["EVIDENCE_MISSING"]))
        self.assertIn("Statements with reference markers", render(report))
        report = review(DRAFT.encode(), "draft.md", piece(), self.desk, AS_OF, dossier(),
                        technical=clean)  # fmt: skip
        self.assertEqual(self.problems(report)["TECHNICAL_DOSSIER_STALE"], "UNKNOWN")
        self.assertNotEqual(self.stage(report, "technical_review")[0], "done")

    def test_new_dossier_does_not_cover_fabricated_quotation(self) -> None:
        content = b"---\nauthor: ada\n---\n" + ARTICLE.split(b"---\n", 2)[2]
        draft = content.decode()
        fabricated = {"check": "quotation", "outcome": "FAIL", "code": "CITATIONS_QUOTE_ABSENT",
                      "detail": "", "line": 6}  # fmt: skip
        report = review(content, "draft.md", proposed(draft), self.desk, AS_OF,
                        dossier(draft, fabricated), technical=self.audit(content))  # fmt: skip
        self.assertEqual(self.problems(report)["QUOTATION_UNVERIFIED"], "FAIL")

    def test_correction_reopens_fact_check_without_exposing_reason(self) -> None:
        summary = node("summary", "summary", link("article"), digest=digest_bytes(DRAFT.encode()))
        gone = event("withdraw-1", "source_withdrawal", "source")
        line = Timeline(Record(record(gone, nodes=[*NODES, summary])))
        report = review(DRAFT.encode(), "draft.md", piece(), self.desk, AS_OF, dossier(),
                        corrections=line)  # fmt: skip
        self.assertEqual(self.problems(report)["CORRECTION_REVIEW_REQUIRED"], "UNKNOWN")
        self.assertNotEqual(self.stage(report, "fact_check")[0], "done")
        self.assertNotIn("PRIVATE-REASON", render(report))

    def test_related_series_respects_publication_visibility(self) -> None:
        index = self.index(
            **{"_series/ballots.md": "---\ntitle: Ballots\nslug: ballots\npublished: false\n---\n"}
        )
        report = review(DRAFT.encode(), "draft.md", proposed(), index, AS_OF, dossier())
        self.assertNotIn(
            "_series/ballots.md", {r["path"] for r in report["suggestions"]["reading"]}
        )
