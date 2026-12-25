"""Registration of the systems area."""

from oc.core.extensions import Extension, Tool
from oc.systems.commands import COMMANDS
from oc.systems.reasons import SystemsReason

EXTENSION = Extension(
    area="systems",
    tools=(
        Tool("systems.compare", "read", "Compare the recorded assumptions of two mechanisms"),
        Tool("systems.count", "read", "Count a synthetic vote exactly as its rule is written"),
        Tool("systems.process", "read", "Read a decision process record without judging it"),
    ),
    commands=COMMANDS,
    reasons=SystemsReason,
    issues=(11,),
)
