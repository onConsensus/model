"""What differs between two indexed revisions."""

from __future__ import annotations

from typing import Any

from oc.core.schema import validate
from oc.index.site import SiteIndex


def changes(old: SiteIndex, new: SiteIndex) -> dict[str, Any]:
    """A `v1/index/changes` document.

    A rename is claimed only when the same blob left one path and appeared at
    another. A file that moved and changed is a deletion and an addition.
    """
    before, after = old.tree.files, new.tree.files
    gone, come = before.keys() - after.keys(), after.keys() - before.keys()
    left: dict[str, list[str]] = {}
    for path in sorted(gone):
        left.setdefault(before[path], []).append(path)
    renamed = []
    for path in sorted(come):
        if sources := left.get(after[path]):
            renamed.append({"from": sources.pop(0), "to": path})
    moved = {item["from"] for item in renamed} | {item["to"] for item in renamed}
    lost = [
        {"url": url, "path": path, "source_kept": path in after}
        for url, path in sorted(old.urls.items())
        if url not in new.urls
    ]
    result = {
        "schema_version": "1.0",
        "from_revision": old.revision,
        "to_revision": new.revision,
        "added": sorted(come - moved),
        "deleted": sorted(gone - moved),
        "modified": sorted(p for p in before.keys() & after.keys() if before[p] != after[p]),
        "renamed": renamed,
        "addresses_added": sorted(new.urls.keys() - old.urls.keys()),
        "addresses_lost": lost,
    }
    validate(result, "v1/index/changes.schema.json")
    return result
