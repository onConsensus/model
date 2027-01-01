"""Plan a replay without starting one.

The plan names the website's own replay command and everything that has to be
in place first. What the operator has not stated is unknown, and an unknown
prerequisite blocks. Nothing is fetched: a missing file is a prerequisite.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from oc.core.canonical import digest_object
from oc.core.contracts import Outcome, check_version
from oc.core.schema import validate
from oc.manifest.findings import Finding, Findings
from oc.manifest.manifest import verify_manifest
from oc.manifest.reasons import ManifestReason as R

ENVIRONMENT = "v1/manifest/environment.schema.json"
PLAN = "v1/manifest/replay_plan.schema.json"
MIB = 1024 * 1024


def _version(text: str) -> str | None:
    found = re.search(r"[0-9]+(?:\.[0-9]+)+(?:[A-Za-z+-][A-Za-z0-9.+-]*)?", text)
    return found.group(0) if found else None


def _tools(manifest: Mapping[str, Any]) -> list[str]:
    """Git, Python and what this study's own code needs, not every tool of the package."""
    suffixes = {item["path"].rpartition(".")[2] for item in manifest["implementation"]["scripts"]}
    extra = {"mod": "go", "go": "go", "mjs": "node", "js": "node"}
    recorded = manifest["toolchain"]["runtimes"] if "provenance" in manifest else ()
    return sorted({"git", "python"} | {extra[s] for s in suffixes & extra.keys()} | set(recorded))


def replay_plan(manifest: Any, environment: Any = None) -> dict[str, Any]:
    """What a replay of this manifest needs, and why it cannot start yet."""
    manifest = verify_manifest(manifest)
    if environment is not None:
        check_version(environment)
        validate(environment, ENVIRONMENT)
    env: Mapping[str, Any] = environment or {}
    findings = Findings()
    needs: list[dict[str, Any]] = []

    def need(kind: str, name: str, needed: str, observed: str | None, met: bool | None) -> None:
        state = "UNKNOWN" if met is None else "MET" if met else "UNMET"
        needs.append(
            {"kind": kind, "name": name, "needed": needed, "observed": observed, "state": state}
        )
        if met is None:
            findings.unknown("prerequisites", R.MANIFEST_PREREQUISITE_UNKNOWN, f"{kind}:{name}")
        elif not met:
            findings.fail("prerequisites", R.MANIFEST_PREREQUISITE_UNMET, f"{kind}:{name}")

    if manifest["verdict"] == Outcome.FAIL:
        findings.fail("package", R.MANIFEST_PACKAGE_REJECTED, manifest["package"]["path"])
    elif manifest["verdict"] == Outcome.UNKNOWN:
        findings.unknown("package", R.MANIFEST_VERIFICATION_INCOMPLETE, manifest["package"]["path"])
    else:
        findings.ok("package", manifest["package"]["path"])
    findings.extend(
        Finding.from_dict(item)
        for item in manifest["findings"]
        if item["required"] and item["outcome"] != Outcome.PASS
    )

    tools = env.get("tools")
    for tool in _tools(manifest):
        recorded = manifest["toolchain"]["runtimes"].get(tool)
        wanted = _version(recorded) if recorded else "any version"
        seen = tools.get(tool) if tools is not None else None
        met = None if tools is None else seen is not None
        if wanted is None or (recorded is None and tool != "git"):
            wanted, met = "a parseable version in the evidence receipt", None
        elif met and recorded:
            met = _version(str(seen)) == wanted
        need("tool", tool, str(wanted), seen, met)
    if not manifest["toolchain"]["runtimes"]:
        need("tool", "runtimes", "a recorded toolchain", None, False)

    image_digest = manifest["toolchain"]["image"]["digest"]
    if image_digest is not None:
        local_image = env.get("runner_image_digest")
        need(
            "tool",
            "runner image",
            image_digest,
            local_image,
            None if local_image is None else local_image == image_digest,
        )

    staged = env.get("staged_modules")
    observed_modules: dict[tuple[str, str], set[str]] = {}
    for module in staged or []:
        observed_modules.setdefault((module["path"], module["version"]), set()).add(module["sum"])
    for module in manifest["toolchain"]["modules"]:
        key = (module["path"], module["version"])
        sums = observed_modules.get(key, set())
        met = None if staged is None or not module["sum"] else sums == {module["sum"]}
        need(
            "module",
            f"{module['path']}@{module['version']}",
            module["sum"] or "a recorded hash",
            next(iter(sums)) if len(sums) == 1 else None,
            met,
        )

    for item in manifest["inputs"]:
        placed = None if item["location"] == "unverified" else item["location"] != "missing"
        need("input", item["path"], item["digest"] or "a recorded digest", item["location"], placed)
        permission = item["permission"]
        allowed = None if permission == "UNKNOWN" else permission == "ALLOW"
        need("permission", item["path"], "ALLOW for retrieve_local", permission, allowed)

    # Two copies: the reconstructed checkout and its Git objects.
    space = 2 * manifest["package"]["bytes"]
    free = env.get("available_bytes")
    need(
        "space",
        "temporary directory",
        f"{space} bytes",
        None if free is None else str(free),
        None if free is None else free >= space,
    )
    network = env.get("network")
    need("isolation", "network", "none", network, None if network is None else network == "none")
    provenance = manifest.get("provenance")
    if provenance is not None:
        for kind, field, staged_field in (
            ("compiler", "compilers", "compilers"),
            ("lockfile", "lockfiles", "staged_lockfiles"),
            ("condition", "operating_conditions", "operating_conditions"),
        ):
            staged_values = env.get(staged_field)
            for name, needed in sorted(provenance[field].items()):
                observed = staged_values.get(name) if staged_values is not None else None
                met = None if needed is None or staged_values is None else observed == needed
                need(kind, name, str(needed), str(observed) if observed is not None else None, met)
    findings.settle("prerequisites")

    study, package = manifest["study"], manifest["package"]["path"]
    ceiling = manifest["resources"]
    body = {
        "schema_version": "1.0",
        "study": study,
        "manifest_digest": manifest["manifest_digest"],
        "status": "READY" if findings.verdict is Outcome.PASS else "BLOCKED",
        "command": {
            "repository": "onConsensus/website",
            # The package was archived after the commit it describes, so the source
            # commit does not contain it. Any checkout holding these bytes will do.
            "checkout_holds": {"path": package, "digest": manifest["package"]["manifest_digest"]},
            "argv": [
                "python3",
                "scripts/cold_replay.py",
                package,
                "--study",
                study,
                "--offline",
                "--require-netns",
                "--receipt-out",
                "replay.json",
            ],
        },
        "prerequisites": needs,
        "resources": {
            "declared_ceiling": ceiling,
            "max_runner_minutes": ceiling["shards"] * ceiling["minutes_per_shard"]
            if ceiling
            else None,
            "temporary_bytes": space,
        },
        "comparison": {
            "exact_bytes": {
                "path": manifest["observation"]["path"],
                "digest": manifest["observation"]["digest"],
            },
            # Verdicts must agree as well. They never replace the byte comparison.
            "declared_semantic": {"controls": manifest["observation"]["controls"]},
        },
        "interpretation": {
            "a_match_shows": "SAME_SOURCE_REPLAY",
            "independent_reproduction": False,
        },
        "authorizes_execution": False,
        "downloads_allowed": False,
        "findings": findings.to_list(),
    }
    if provenance is not None:
        body["workflow"] = provenance["workflow"]
    plan = body | {"plan_digest": digest_object("manifest.replay_plan", body)}
    validate(plan, PLAN)
    return plan
