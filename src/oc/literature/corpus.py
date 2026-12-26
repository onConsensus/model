"""What a search may use: versions, notes on them, and who disagrees with whom."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from oc.bibliography.library import Library, Version, load_library
from oc.bibliography.notes import Note, read_notes
from oc.core.canonical import digest_object, load_file
from oc.core.contracts import check_version
from oc.core.errors import OcError
from oc.core.interfaces import Action, RightsEvaluator, RightsResult
from oc.core.schema import validate
from oc.literature.question import Lexicon, Term
from oc.literature.reasons import LiteratureReason as R

AGAINST = frozenset({"opposes", "does_not_replicate", "limits"})


@dataclass(frozen=True, slots=True)
class Stance:
    """One note about another. Written by a machine, it is a proposal."""

    note_id: str
    stance: str
    target: str
    origin: str


@dataclass(frozen=True, slots=True)
class View:
    """The part of a corpus that one audience may use, decided before any ranking."""

    versions: tuple[Version, ...]
    notes: tuple[Note, ...]
    stances: tuple[Stance, ...]
    withheld: tuple[str, ...]


class Corpus:
    def __init__(
        self,
        library: Library,
        notes: Iterable[Note],
        stances: Any,
        lexicon: Lexicon,
        rights: RightsEvaluator,
        policy_revision: str,
    ) -> None:
        check_version(stances)
        validate(stances, "v1/literature/stances.schema.json")
        self.library = library
        self.notes = {note.note_id: note for note in notes}
        self.lexicon = lexicon
        self.rights = rights
        self.policy_revision = policy_revision
        self.stances = tuple(
            Stance(s["note_id"], s["stance"], s["target"], s["origin"]) for s in stances["stances"]
        )
        for item in self.stances:
            if item.note_id == item.target or not {item.note_id, item.target} <= set(self.notes):
                raise OcError(R.LITERATURE_STANCE_INVALID, "a stance needs two known notes",
                              where=item.note_id)  # fmt: skip
        self.terms: dict[str, tuple[Term, ...]] = {
            note.note_id: lexicon.read(note.text)[0] for note in self.notes.values()
        }

    @property
    def digest(self) -> str:
        return digest_object("literature.corpus", {
            "library": self.library.digest,
            "notes": sorted(
                [n.note_id, n.version, n.kind, n.text, n.basis, n.origin, n.author, n.digest,
                 [str(p) for p in n.places], list(n.targets)] for n in self.notes.values()),
            "stances": sorted([s.note_id, s.stance, s.target, s.origin] for s in self.stances),
        })  # fmt: skip

    def view(self, audience: str, *, hosted: bool = False) -> View:
        """Notes come from a held copy, so they need permission to use that copy.

        `withheld` says that something is missing and why, without saying what.
        """
        action = Action.TRANSFER_HOSTED if hosted else Action.RETRIEVE_LOCAL
        codes: set[str] = set()
        notes = []
        for note in self.notes.values():
            answer = self.library.permission(
                note.version, action, self.rights, audience, self.policy_revision
            )
            if answer.result is RightsResult.ALLOW:
                notes.append(note)
            else:
                codes.add(f"RIGHTS_{'DENIED' if answer.result is RightsResult.DENY else 'UNKNOWN'}")
        kept = {note.note_id for note in notes}
        stances = tuple(s for s in self.stances if {s.note_id, s.target} <= kept)
        versions = tuple(v for v in self.library.versions.values() if not v.content or v.copies)
        return View(versions, tuple(notes), stances, tuple(sorted(codes)))


def load_corpus(folder: Path, as_of: str, rights: RightsEvaluator, policy: str) -> Corpus:
    library = load_library(folder, as_of)
    return Corpus(
        library,
        read_notes(load_file(folder / "notes.json"), library),
        load_file(folder / "stances.json"),
        Lexicon(load_file(folder / "lexicon.json")),
        rights,
        policy,
    )
