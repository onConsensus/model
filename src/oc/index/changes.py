"""What differs between two indexed revisions."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from oc.core.schema import validate
from oc.index.site import SiteIndex


def changes(old: SiteIndex, new: SiteIndex) -> dict[str, Any]:
    """A `v1/index/changes` document.

    A rename is claimed only when the same blob left one path and appeared at
    another. A file that moved and changed is a deletion and an addition.
    """
    before, after = old.tree.entries, new.tree.entries
    gone, come = before.keys() - after.keys(), after.keys() - before.keys()
    left: dict[tuple[str, str], list[str]] = defaultdict(list)
    right: dict[tuple[str, str], list[str]] = defaultdict(list)
    for path in sorted(gone):
        left[before[path].blob, before[path].mode].append(path)
    for path in sorted(come):
        right[after[path].blob, after[path].mode].append(path)
    renamed = [
        {"from": left[key][0], "to": paths[0]}
        for key, paths in right.items()
        if len(left.get(key, ())) == 1 and len(paths) == 1
    ]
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
        "modified": sorted(
            p
            for p in before.keys() & after.keys()
            if (before[p].mode, before[p].blob) != (after[p].mode, after[p].blob)
        ),
        "renamed": renamed,
        "addresses_added": sorted(new.urls.keys() - old.urls.keys()),
        "addresses_lost": lost,
        "addresses_reassigned": [
            {"url": url, "from": old.urls[url], "to": new.urls[url]}
            for url in sorted(old.urls.keys() & new.urls.keys())
            if old.urls[url] != new.urls[url]
        ],
    }
    validate(result, "v1/index/changes.schema.json")
    return result
