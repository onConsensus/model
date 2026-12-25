"""Registration of the citations area."""

from oc.citations.cli import COMMANDS
from oc.citations.reasons import CitationsReason
from oc.core.extensions import Extension, Tool

EXTENSION = Extension(
    area="citations",
    tools=(
        Tool("citations.check", "read", "Check an article's citations against held sources"),
        Tool("citations.survey", "read", "Count the publication's citations by outcome"),
    ),
    commands=COMMANDS,
    reasons=CitationsReason,
    issues=(21,),
)
