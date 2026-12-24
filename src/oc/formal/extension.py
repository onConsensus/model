"""Registration of the formal area."""

from oc.core.extensions import Extension, Tool
from oc.formal.commands import COMMANDS
from oc.formal.reasons import FormalReason

EXTENSION = Extension(
    area="formal",
    tools=(
        Tool("formal.review", "read", "Say what the recorded evidence of a claim supports"),
        Tool("formal.overlap", "read", "Compare the majorities of two small member sets"),
    ),
    commands=COMMANDS,
    reasons=FormalReason,
    issues=(17,),
)
