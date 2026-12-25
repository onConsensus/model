"""Registration of the editions area."""

from oc.core.extensions import Extension, Tool
from oc.editions.cli import COMMANDS
from oc.editions.reasons import EditionsReason

EXTENSION = Extension(
    area="editions",
    tools=(Tool("edition.trace", "read", "Trace a research edition to its evidence and status"),),
    commands=COMMANDS,
    reasons=EditionsReason,
    issues=(22,),
)
