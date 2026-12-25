"""Registration of the index area."""

from oc.core.extensions import Extension, Tool
from oc.index.cli import COMMANDS
from oc.index.reasons import IndexReason

EXTENSION = Extension(
    area="index",
    tools=(
        Tool("index.build", "read", "Index the publication at one revision"),
        Tool("index.page", "read", "List the sources of one page"),
        Tool("index.source", "read", "List the pages that use one source"),
    ),
    commands=COMMANDS,
    reasons=IndexReason,
    issues=(4,),
)
