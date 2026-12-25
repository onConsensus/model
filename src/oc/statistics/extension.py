"""Registration of the statistics area."""

from oc.core.extensions import Extension, Tool
from oc.statistics.cli import COMMANDS
from oc.statistics.reasons import StatisticsReason

EXTENSION = Extension(
    area="statistics",
    tools=(Tool("statistics.check", "read", "Assess aggregated counts and split overlap"),),
    commands=COMMANDS,
    reasons=StatisticsReason,
    issues=(15,),
)
