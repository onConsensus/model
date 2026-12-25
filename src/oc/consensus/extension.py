"""Registration of the consensus area."""

from oc.consensus.commands import COMMANDS
from oc.consensus.reasons import ConsensusReason
from oc.core.extensions import Extension, Tool

EXTENSION = Extension(
    area="consensus",
    tools=(
        Tool("consensus.analyze", "read", "Annotate one trace with separate safety and progress"),
        Tool("consensus.change", "read", "Compare the majorities of two member sets"),
    ),
    commands=COMMANDS,
    reasons=ConsensusReason,
    issues=(18,),
)
