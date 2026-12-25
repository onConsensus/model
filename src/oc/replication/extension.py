"""Registration of the replication area."""

from oc.core.extensions import Extension, Tool
from oc.replication.cli import COMMANDS
from oc.replication.reasons import ReplicationReason

EXTENSION = Extension(
    area="replication",
    tools=(Tool("replication.compare", "read", "Compare a recorded attempt with its source"),),
    commands=COMMANDS,
    reasons=ReplicationReason,
    issues=(25,),
)
