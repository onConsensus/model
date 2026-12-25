"""Registration of the design area."""

from oc.core.extensions import Extension, Tool
from oc.design.cli import COMMANDS
from oc.design.reasons import DesignReason

EXTENSION = Extension(
    area="design",
    tools=(Tool("design.review", "read", "Check a study plan against the design rules"),),
    commands=COMMANDS,
    reasons=DesignReason,
    issues=(13,),
)
