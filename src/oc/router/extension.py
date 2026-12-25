"""Registration of the router area."""

from oc.core.extensions import Extension
from oc.router.cli import COMMANDS
from oc.router.reasons import RouterReason

EXTENSION = Extension(area="router", commands=COMMANDS, reasons=RouterReason, issues=(19,))
