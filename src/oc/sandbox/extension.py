"""Registration of the sandbox area."""

from oc.core.extensions import Extension, Tool
from oc.sandbox.reasons import SandboxReason

EXTENSION = Extension(
    area="sandbox",
    tools=(
        Tool("sandbox.test", "scratch", "Run an allowlisted check in a disposable worker"),
        Tool("sandbox.propose", "propose", "Produce a diff in a disposable worker"),
    ),
    reasons=SandboxReason,
    issues=(12,),
)
