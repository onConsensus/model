"""Core's own registration. Other areas follow this file as the example."""

from oc.core.cli import COMMANDS
from oc.core.extensions import Extension, Tool

EXTENSION = Extension(
    area="core",
    tools=(Tool("claim.explain", "read", "Explain a claim from exact, permitted evidence"),),
    commands=COMMANDS,
    issues=(2,),
)
