"""Registration of the runtime area."""

from oc.core.extensions import Extension
from oc.runtime.cli import COMMANDS
from oc.runtime.reasons import RuntimeReason

EXTENSION = Extension(area="runtime", commands=COMMANDS, reasons=RuntimeReason, issues=(28,))
