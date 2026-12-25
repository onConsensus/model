"""Registration of the bibliography area."""

from oc.bibliography.cli import COMMANDS
from oc.bibliography.reasons import BibliographyReason
from oc.core.extensions import Extension, Tool

EXTENSION = Extension(
    area="bibliography",
    tools=(
        Tool("bibliography.identify", "read", "Normalize identifiers"),
        Tool("bibliography.resolve", "read", "Group stored responses into works and versions"),
        Tool("bibliography.papers", "read", "List the works the publication annotates"),
    ),
    commands=COMMANDS,
    reasons=BibliographyReason,
    issues=(8,),
)
