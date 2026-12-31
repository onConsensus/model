"""Registration of the fact-check area."""

from oc.core.extensions import Extension, Tool
from oc.factcheck.cli import COMMANDS
from oc.factcheck.reasons import FactcheckReason

EXTENSION = Extension(
    area="factcheck",
    tools=(
        Tool("factcheck.dossier", "read", "Build an advisory scientific dossier"),
        Tool("factcheck.review", "read", "List what a fact-checker must look at"),
        Tool("factcheck.coverage", "read", "Explain what a study's result bindings cover"),
    ),
    commands=COMMANDS,
    reasons=FactcheckReason,
    issues=(23,),
)
