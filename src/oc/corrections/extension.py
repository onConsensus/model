"""Registration of the corrections area."""

from oc.core.extensions import Extension, Tool
from oc.corrections.cli import COMMANDS
from oc.corrections.reasons import CorrectionsReason

EXTENSION = Extension(
    area="corrections",
    tools=(
        Tool("corrections.impact", "read", "Private report of what a change affects"),
        Tool("corrections.public", "read", "What readers may know about a change"),
    ),
    commands=COMMANDS,
    reasons=CorrectionsReason,
    issues=(29,),
)
