"""Registration of the systems area."""

from oc.core.extensions import Extension, Tool
from oc.systems.commands import COMMANDS
from oc.systems.reasons import SystemsReason

EXTENSION = Extension(
    area="systems",
    tools=(
        Tool("systems.compare", "read", "Compare the recorded assumptions of two mechanisms"),
        Tool("systems.count", "read", "Count a synthetic vote exactly as its rule is written"),
        Tool("systems.process", "read", "Read a decision process record without judging it"),
        Tool("systems.governance", "read", "Compare versioned governance and consensus profiles"),
        Tool("systems.apportion", "read", "Compute exact bounded synthetic seat allocations"),
        Tool("systems.pairwise", "read", "Compute pairwise majority over synthetic rankings"),
        Tool("systems.game", "read", "Check pure equilibria in finite synthetic games"),
        Tool("systems.incentives", "read", "Check unilateral synthetic reporting incentives"),
        Tool("systems.delegation", "read", "Resolve synthetic delegation chains"),
        Tool("systems.sortition", "read", "Compute probabilities for a synthetic committee"),
        Tool(
            "systems.verify-process",
            "read",
            "Verify authorized structured adoption and rule evidence",
        ),
    ),
    commands=COMMANDS,
    reasons=SystemsReason,
    issues=(11,),
)
