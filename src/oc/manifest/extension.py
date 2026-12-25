"""Registration of the manifest area."""

from oc.core.extensions import Extension, Tool
from oc.manifest.cli import COMMANDS
from oc.manifest.reasons import ManifestReason

EXTENSION = Extension(
    area="manifest",
    tools=(
        Tool("package.verify", "read", "Verify an evidence package and describe its inputs"),
        Tool("replay.plan", "read", "List what a replay needs, without starting it"),
    ),
    commands=COMMANDS,
    reasons=ManifestReason,
    issues=(9,),
)
