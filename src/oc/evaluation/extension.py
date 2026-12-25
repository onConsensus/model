"""Registration of the evaluation area."""

from oc.core.extensions import Extension, Tool
from oc.evaluation.cli import COMMANDS
from oc.evaluation.reasons import EvaluationReason
from oc.evaluation.taxonomy import READ_TOOL

EXTENSION = Extension(
    area="evaluation",
    tools=(Tool(READ_TOOL, "read", "Read a source listed in an evaluation case"),),
    commands=COMMANDS,
    reasons=EvaluationReason,
    issues=(10,),
)
