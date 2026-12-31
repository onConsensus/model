"""The advisory report for an editor, as data and as text."""

from __future__ import annotations

from typing import Any

from oc.core.contracts import Outcome
from oc.core.interfaces import ReviewRegistry
from oc.core.schema import validate
from oc.editorial.checks import Draft, Problem, check
from oc.editorial.piece import Piece
from oc.editorial.reasons import EditorialReason as R
from oc.editorial.stages import Result, assess
from oc.editorial.suggest import literature_leads, suggest
from oc.index.site import SiteIndex


def _readiness(results: list[Result]) -> dict[str, bool]:
    """Four separate answers. None is derived from the one before it."""

    def done(group: str) -> bool:
        return all(r.state == "done" for r in results if r.stage.group == group)

    states = {r.stage.name: r.state for r in results}
    return {
        "draft_ready": done("draft"), "reviewed": done("review"), "approved": done("approval"),
        "published": states["release"] == "done",
    }  # fmt: skip


def review(
    content: bytes, path: str, document: Any, index: SiteIndex, as_of: str,
    dossier: Any = None, queue: Any = None, reviews: ReviewRegistry | None = None,
    *, literature: Any = None,
) -> dict[str, Any]:  # fmt: skip
    """A `v1/editorial/report` document. It advises. It approves nothing."""
    piece, draft = Piece(document, as_of), Draft(content, path, index)
    if dossier is not None:
        validate(dossier, "v1/citations/dossier.schema.json")
    if queue is not None:
        validate(queue, "v1/factcheck/queue.schema.json")
    problems = check(draft, piece, dossier, queue)
    registry = reviews or piece
    released = {o["at"] for o in piece.observations
                if o["kind"] == "publication" and o["state"] == "published"
                and o["subject_digest"] == draft.digest}  # fmt: skip
    for at in sorted(released):
        history = Piece(document, at)
        prior = assess(history, draft.digest, (), reviews or history)
        if any(r.state != "done" for r in prior if r.stage.group in ("review", "approval")):
            problems.append(Problem("release", Outcome.FAIL, R.EDITORIAL_RELEASED_UNAPPROVED, path))
            break
    results = assess(piece, draft.digest, problems, registry)
    suggestions = suggest(draft, piece.slug, as_of)
    if literature is not None:
        suggestions["literature"] = literature_leads(literature, as_of)
    merged = any(o["kind"] == "pull_request" and o["state"] == "merged"
                 and o["subject_digest"] == draft.digest for o in piece.observations)  # fmt: skip
    report = {
        "schema_version": "1.0", "slug": piece.slug, "draft": draft.digest,
        "revision": index.revision, "as_of": as_of,
        "label": "published" if _readiness(results)["published"] else
                 "merged" if merged else "proposed",
        "readiness": _readiness(results),
        "stages": [r.to_dict() for r in results],
        "problems": [p.to_dict() for p in sorted(problems, key=lambda p: (
            p.outcome is not Outcome.FAIL, p.stage, p.code, p.where, p.detail))],
        "people": {"authors": piece.slugs("author"), "editors": piece.slugs("editor")},
        "suggestions": suggestions,
    }  # fmt: skip
    validate(report, "v1/editorial/report.schema.json")
    return report


_ANSWER = {True: "yes", False: "no"}


def render(report: dict[str, Any]) -> str:
    """The same report in Markdown."""
    ready = report["readiness"]
    out = [
        f"# Editorial review: {report['slug']}", "",
        f"This piece is **{report['label']}**. This report advises. It approves nothing.", "",
        f"- Draft: `{report['draft']}`",
        f"- Publication: `{report['revision']}`",
        f"- As of: {report['as_of']}", "",
        "| Question | Answer |", "|---|---|",
        f"| Is the draft ready? | {_ANSWER[ready['draft_ready']]} |",
        f"| Is it reviewed? | {_ANSWER[ready['reviewed']]} |",
        f"| Has the author approved it? | {_ANSWER[ready['approved']]} |",
        f"| Is this version published? | {_ANSWER[ready['published']]} |", "",
        "## Stages", "", "| Stage | State | Owner | Expires | Next action | Reasons |",
        "|---|---|---|---|---|---|",
    ]  # fmt: skip
    for s in report["stages"]:
        codes = "<br>".join(f"`{c}`" for c in s["codes"])
        cells = (s["stage"], s["state"], s["owner"], s["expires"] or "", s["next_action"] or "")
        out.append("| " + " | ".join((*cells, codes)) + " |")
    out += ["", "## Findings", ""]
    for p in report["problems"]:
        what = "Against the standards" if p["outcome"] == "FAIL" else "Not known"
        count = f", {p['count']} times" if p["count"] > 1 else ""
        note = " The editor may settle this." if p["editor_may_settle"] else ""
        detail = f" ({p['detail']})" if p["detail"] else ""
        out.append(f"- {what}: `{p['code']}` at `{p['where']}`{detail}{count}.{note}")
    if not report["problems"]:
        out.append("None.")
    found = report["suggestions"]
    out += ["", "## Suggestions", ""]
    out += [f"- Related: `{r['path']}` ({', '.join(r['shared'])})" for r in found["related"]]
    out += [f"- Similar title: `{d['path']}` ({d['title_overlap_percent']} %)"
            for d in found["possible_duplicates"]]  # fmt: skip
    out += [f"- Source: `{s['paper']}`, cited by {', '.join(s['cited_by'])}"
            for s in found["sources"]]  # fmt: skip
    out += [f"- Reading: `{r['path']}`, near {', '.join(r['near'])}" for r in found["reading"]]
    out += [f"- Glossary: `{g['term']}` {g['kind'].replace('_', ' ')} {g['other']}".rstrip()
            for g in found["glossary"]]  # fmt: skip
    if reading := found.get("literature"):
        out.append(f"- Literature matrix `{reading['matrix_digest']}` ({reading['status']}).")
        for item in reading["works"]:
            versions = ", ".join(f"`{version}`" for version in item["unread_versions"])
            suffix = f". Unread versions: {versions}" if versions else ""
            out.append(f"  - `{item['work']}`{suffix}")
    if not any(found.values()):
        out.append("None.")
    return "\n".join(out) + "\n"
