"""Compare the search modes on fixed questions with known answers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from oc.core.contracts import check_version
from oc.core.schema import validate
from oc.literature.search import MODES, Search

CUT = 5


def _share(count: int, total: int) -> dict[str, Any]:
    """A share always travels with its denominator. Nothing measured is null, not zero."""
    return {"count": count, "total": total, "permille": count * 1000 // total if total else None}


def measure(search: Search, document: Any) -> dict[str, Any]:
    """recall@5 counts relevant works. Citation precision counts cited notes.

    A question whose right answer is "nothing" is counted apart: returning
    anything for it is an error that neither share would show.
    """
    check_version(document)
    validate(document, "v1/literature/questions.schema.json")
    modes = []
    for mode in MODES:
        works, cited, opposing, empty = [0, 0], [0, 0], [0, 0], [0, 0]
        misses = []
        for item in document["questions"]:
            result: Mapping[str, Any] = search.run(item["text"], mode=mode, limit=CUT)
            found = {row["work"] for row in result["rows"]}
            wanted = set(item["works"])
            if not wanted:
                empty[0] += not found
                empty[1] += 1
                continue
            works[0] += len(found & wanted)
            works[1] += len(wanted)
            notes = [n["note_id"] for row in result["rows"] for n in row["result"]]
            cited[0] += len(set(notes) & set(item["notes"]))
            cited[1] += len(notes)
            against = {a["note"]["note_id"] for a in result["against"]}
            opposing[0] += len(against & set(item["opposing"]))
            opposing[1] += len(item["opposing"])
            if lost := sorted(wanted - found) + sorted(set(item["opposing"]) - against):
                misses.append({"question_id": item["question_id"], "missing": lost})
        modes.append({
            "mode": mode, "recall_at_5": _share(*works), "citation_precision": _share(*cited),
            "opposing_recall": _share(*opposing), "correctly_empty": _share(*empty),
            "misses": misses,
        })  # fmt: skip
    result = {"schema_version": "1.0", "questions": len(document["questions"]),
              "corpus_digest": search.corpus.digest, "modes": modes}  # fmt: skip
    validate(result, "v1/literature/measurement.schema.json")
    return result
