"""Registration of the editorial area."""

from oc.core.extensions import Extension, Tool
from oc.editorial.cli import COMMANDS
from oc.editorial.reasons import EditorialReason

EXTENSION = Extension(
    area="editorial",
    tools=(
        Tool("editorial.review", "read", "Show where one piece stands"),
        Tool("editorial.survey", "read", "Count open questions over a snapshot"),
    ),
    commands=COMMANDS,
    reasons=EditorialReason,
    issues=(26,),
)
