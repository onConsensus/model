"""Registration of the engineering area."""

from oc.core.extensions import Extension, Tool
from oc.engineering.cli import COMMANDS
from oc.engineering.reasons import EngineeringReason

EXTENSION = Extension(
    area="engineering",
    tools=(
        Tool("engineering.impact", "read", "List what changed paths can affect at one revision"),
        Tool("engineering.source", "read", "Explain lines of a file at one revision"),
        Tool("engineering.compatibility", "read", "Review API, schema and dependency changes"),
        Tool("engineering.diagnose", "read", "Classify a CI run and rank causes of a failure"),
        Tool("engineering.plan", "propose", "Plan a supervised repair of one supported cause"),
    ),
    commands=COMMANDS,
    reasons=EngineeringReason,
    issues=(24,),
)
