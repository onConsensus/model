"""Registration of the operations area."""

from oc.core.extensions import Extension
from oc.operations.cli import COMMANDS
from oc.operations.reasons import OperationsReason

EXTENSION = Extension(area="operations", commands=COMMANDS, reasons=OperationsReason, issues=(27,))
