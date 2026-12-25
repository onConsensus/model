"""Registration of the literature area."""

from oc.core.extensions import Extension, Tool
from oc.literature.cli import COMMANDS
from oc.literature.reasons import LiteratureReason

EXTENSION = Extension(
    area="literature",
    tools=(
        Tool("literature.search", "read", "Compare the literature on one question"),
        Tool("literature.measure", "read", "Compare search modes on fixed questions"),
    ),
    commands=COMMANDS,
    reasons=LiteratureReason,
    issues=(20,),
)
