"""Registration of the gap area."""

from oc.core.extensions import Extension
from oc.gap.cli import COMMANDS
from oc.gap.reasons import GapReason

EXTENSION = Extension(area="gap", commands=COMMANDS, reasons=GapReason, issues=(31,))
