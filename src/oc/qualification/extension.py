"""Registration of the qualification area."""

from oc.core.extensions import Extension
from oc.qualification.cli import COMMANDS
from oc.qualification.reasons import QualificationReason

EXTENSION = Extension(
    area="qualification", commands=COMMANDS, reasons=QualificationReason, issues=(30,)
)
