"""Plan historical schema changes without transforming or writing a register."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from oc.recovery.register import TABS, check_profile, profile_digest


def profile_delta(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    """Describe exact role renames and reordering under the same register authority."""
    old, new = check_profile(dict(before)), check_profile(dict(after))
    fixed = (
        "project",
        "register_id",
        "custodian_ref",
        "project_names",
        "evidence_id_prefix",
        "kinds",
        "disputed_statuses",
        "excluded_registers",
    )
    differences = [name for name in fixed if old[name] != new[name]]
    tabs = {}
    for tab in TABS:
        left, right = old[tab], new[tab]
        a = {role: column for role, column in left["roles"].items() if column is not None}
        b = {role: column for role, column in right["roles"].items() if column is not None}
        old_other = set(left["columns"]) - set(a.values())
        new_other = set(right["columns"]) - set(b.values())
        if a.keys() != b.keys():
            differences.append(f"{tab}.roles")
        if old_other != new_other:
            differences.append(f"{tab}.unmapped_columns")
        if not left.get("sheet_id") or left.get("sheet_id") != right.get("sheet_id"):
            differences.append(f"{tab}.sheet_id")
        tabs[tab] = {
            "fields": [
                {"role": role, "before": a.get(role), "after": b.get(role)}
                for role in sorted(a.keys() | b.keys())
            ],
            "shared_unmapped_columns": sorted(old_other & new_other),
            "header_changed": left["columns"] != right["columns"],
        }
    return {
        "from_profile": profile_digest(old),
        "to_profile": profile_digest(new),
        "status": "INCOMPATIBLE" if differences else "MAPPABLE",
        "conflicts": differences,
        "tabs": tabs,
    }
