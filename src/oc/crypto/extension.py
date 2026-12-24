"""Registration of the crypto area."""

from oc.core.extensions import Extension, Tool
from oc.crypto.commands import COMMANDS
from oc.crypto.reasons import CryptoReason

EXTENSION = Extension(
    area="crypto",
    tools=(
        Tool("crypto.card", "read", "Show a primitive with its sources and gaps"),
        Tool("crypto.signatures", "read", "Read recorded signatures against a key history"),
        Tool("crypto.privacy", "read", "Check whether a privacy statement is complete"),
        Tool("crypto.proof", "read", "Read a recorded proof against its statement"),
        Tool("crypto.vectors", "read", "Check whether test vectors may be used"),
    ),
    commands=COMMANDS,
    reasons=CryptoReason,
    issues=(16,),
)
