"""Builds the synthetic CI failures. Every page, study and log line is invented.

Each case holds the tree at the failing commit, a record of the run and, for
tests only, the known cause and repair. Every case with a cause also changes a
file that is not the cause. Run `python tests/engineering/bundles.py` to
rewrite the committed fixtures.
"""

from __future__ import annotations

import hashlib
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import oc_testing
from oc.core.canonical import pretty

WORKFLOW = ".github/workflows/check.yml"
CONFIG = "collections:\n  posts:\n    output: true\n"
STUDY = "MEMBERS = 7\n\n\ndef run() -> int:\n    return 2 * MEMBERS\n"
GUARD = """\
---
layout: default
---
<h1>{{ page.title }}</h1>
{% if page.embargo_until %}
<p>Sealed.</p>
{% else %}
{{ content }}
{% endif %}
"""
ROUTER = '''\
"""Synthetic router. The first rule that matches decides the lane."""

from fnmatch import fnmatchcase

RULES = (
    ("_posts/*", "editorial"),
    ("scripts/*", "infra"),
    ("methodology/*", "science"),
)


def classify(path):
    for pattern, lane in RULES:
        if fnmatchcase(path, pattern):
            return {lane}, [pattern]
    return {"all"}, []
'''


def workflow(*commands: str) -> str:
    steps = "".join(
        f"      - name: Step {n}\n        run: {c}\n" for n, c in enumerate(commands, 1)
    )
    return f"""\
name: check
on: [pull_request]
permissions:
  contents: read
jobs:
  prepare:
    runs-on: ubuntu-latest
    steps:
      - run: echo ready
  verify:
    needs: prepare
    runs-on: ubuntu-latest
    steps:
{steps}  report:
    needs: verify
    runs-on: ubuntu-latest
    steps:
      - run: echo done
"""


@dataclass(frozen=True)
class Failure:
    family: str
    tree: dict[str, str]
    log: list[str]
    changed: dict[str, list[int] | None]
    cause: tuple[str, int]  # path and a line inside the top hypothesis
    repair: dict[str, str]
    record: dict[str, Any] = field(default_factory=dict)

    def document(self, name: str, **changes: Any) -> dict[str, Any]:
        head = f"fixture:{name}"
        return (
            {
                "schema_version": "1.0",
                "run_id": 1001,
                "attempt": 1,
                "latest_attempt": 1,
                "event": "pull_request",
                "draft": False,
                "on_default_branch": False,
                "head": head,
                "expected_head": head,
                "workflow": WORKFLOW,
                "jobs": [
                    {"job": "prepare", "conclusion": "success", "steps": [], "log": []},
                    {
                        "job": "verify",
                        "conclusion": "failure",
                        "steps": [{"number": 1, "name": "Step 1", "conclusion": "failure"}],
                        "log": self.log,
                    },
                    {"job": "report", "conclusion": "skipped", "steps": [], "log": []},
                ],
                "required": ["verify"],
                "changed": [{"path": p, "lines": v} for p, v in sorted(self.changed.items())],
                "repeats": [],
                "reviewer_minutes": None,
            }
            | self.record
            | changes
        )


JEKYLL = "bundle exec jekyll build"
DEFAULT = "{% include head.html %}\n{{ content }}\n"

CASES: dict[str, Failure] = {
    "include": Failure(
        family="LIQUID_INCLUDE",
        tree={
            "_config.yml": CONFIG,
            "_layouts/default.html": DEFAULT,
            "_includes/head.html": "<title>{{ page.title }}</title>\n",
            "_includes/site-foot.html": "<footer>Synthetic</footer>\n",
            "index.html": "---\nlayout: default\ntitle: Home\n---\n{% include foot.html %}\n",
            WORKFLOW: workflow(JEKYLL),
        },
        log=[
            "Liquid Exception: Could not locate the included file 'foot.html' in any of "
            "[\"_includes\"]. Ensure it exists in one of those directories.",
        ],
        changed={"_includes/head.html": [1, 1], "_includes/site-foot.html": None},
        cause=("index.html", 5),
        repair={
            "index.html": "---\nlayout: default\ntitle: Home\n---\n{% include site-foot.html %}\n"
        },
    ),
    "data-join": Failure(
        family="DATA_JOIN",
        tree={
            "_config.yml": CONFIG,
            "_layouts/default.html": "{{ site.data.sections[page.section].name }}\n{{ content }}\n",
            "_data/sections.yml": "protocols:\n  name: Protocols\nculture:\n  name: Culture\n",
            "_posts/2026-01-01-demo.md": (
                "---\nlayout: default\ntitle: Demo\nsection: protocol\n---\nText.\n"
            ),
            "scripts/validate.rb": 'ALLOWED = File.read("_data/sections.yml")\n'
            "puts '_posts/2026-01-01-demo.md'\n",
            WORKFLOW: workflow("ruby scripts/validate.rb"),
        },
        log=["_posts/2026-01-01-demo.md: unknown section 'protocol'"],
        changed={"_posts/2026-01-01-demo.md": [1, 6], "scripts/validate.rb": [2, 2]},
        cause=("_posts/2026-01-01-demo.md", 4),
        repair={
            "_posts/2026-01-01-demo.md": (
                "---\nlayout: default\ntitle: Demo\nsection: protocols\n---\nText.\n"
            )
        },
    ),
    "study": Failure(
        family="STUDY_CHANGE",
        tree={
            "methodology/demo/study.py": STUDY,
            "methodology/demo/notes.md": "Notes on a synthetic study.\n",
            "methodology/demo/result.json": pretty(
                {
                    "inputs": {
                        "study.py": hashlib.sha256(STUDY.replace("7", "5").encode()).hexdigest()
                    },
                    "value": 10,
                }
            ),
            "scripts/run_studies.py": "STUDIES = ('methodology/demo/study.py',)\n",
            "scripts/helper.py": "WIDTH = 80\n",
            WORKFLOW: workflow("python3 scripts/run_studies.py"),
        },
        log=["methodology/demo/result.json: expected 10, observed 14"],
        changed={"methodology/demo/study.py": [1, 1], "scripts/helper.py": [1, 1]},
        cause=("methodology/demo/study.py", 1),
        repair={"methodology/demo/study.py": STUDY.replace("7", "5")},
    ),
    "ci-lane": Failure(
        family="CI_LANE",
        tree={
            "scripts/ci_lanes.py": ROUTER,
            "scripts/run_studies.py": "STUDIES = ()\n",
            "scripts/test_ci_lanes.py": "import ci_lanes\n\nprint(ci_lanes.RULES)\n",
            WORKFLOW: workflow("python3 -m unittest discover -s scripts -p 'test_ci_lanes.py'"),
        },
        log=[
            "FAIL: test_study_runner (test_ci_lanes.Routes)",
            "AssertionError: 'scripts/run_studies.py' is in lanes ['infra'], expected 'science'",
        ],
        changed={"scripts/run_studies.py": [1, 1], "scripts/test_ci_lanes.py": [3, 3]},
        cause=("scripts/ci_lanes.py", 7),
        repair={
            "scripts/ci_lanes.py": ROUTER.replace(
                '    ("scripts/*", "infra"),\n',
                '    ("scripts/run_studies.py", "science"),\n    ("scripts/*", "infra"),\n',
            )
        },
    ),
    "preview-width": Failure(
        family="PREVIEW_WIDTH",
        tree={
            "_config.yml": CONFIG,
            "_layouts/default.html": '<link href="/assets/css/main.css">\n{{ content }}\n',
            "_sass/_base.scss": "main {\n  max-width: 1200px;\n  width: 100%;\n}\n",
            "_sass/_table.scss": "/* synthetic */\n.table {\n  min-width: 480px;\n}\n",
            "assets/css/main.scss": '---\n---\n@import "base";\n@import "table";\n'
            "@media (min-width: 900px) { main { width: 100%; } }\n",
            "index.html": "---\nlayout: default\n---\nText.\n",
            "tests/mobile/check.js": "const routes = ['/'];\n",
            WORKFLOW: workflow(JEKYLL, "node tests/mobile/check.js"),
        },
        log=["FAIL overflow 390px /: scrollWidth 480 > clientWidth 390"],
        changed={"_sass/_base.scss": [2, 2], "_sass/_table.scss": [3, 3]},
        cause=("_sass/_table.scss", 3),
        repair={"_sass/_table.scss": "/* synthetic */\n.table {\n  width: 100%;\n}\n"},
    ),
    "publication-gate": Failure(
        family="PUBLICATION_GATE",
        tree={
            "_config.yml": CONFIG,
            "_layouts/default.html": "{{ content }}\n",
            "_layouts/post.html": GUARD.replace("{% else %}\n{{ content }}\n{% endif %}",
                                                "{% endif %}\n{{ content }}"),
            "_posts/2026-01-01-sealed-demo.md": (
                "---\nlayout: post\ntitle: Demo\nembargo_until: 2026-06-01\n---\nBody.\n"
            ),
            "scripts/assert_embargo.rb": "puts 'synthetic'\n",
            WORKFLOW: workflow(JEKYLL, "ruby scripts/assert_embargo.rb _site"),
        },
        log=["LEAK: sealed body of 'sealed-demo' is in _site/feed/sealed-demo/index.html"],
        changed={"_layouts/post.html": [5, 8], "_layouts/default.html": [1, 1]},
        cause=("_layouts/post.html", 8),
        repair={"_layouts/post.html": GUARD},
        record={"draft": True},
    ),
}  # fmt: skip

# Same tree, but the record must not lead to a cause.
NEGATIVE = {
    "stale": ("include", {"expected_head": "fixture:newer"}),
    "unsupported": ("include", {"log": ["Process completed with exit code 1."]}),
}


def bundle(name: str) -> dict[str, bytes]:
    source, changes = NEGATIVE.get(name, (name, {}))
    case, changes = CASES[source], dict(changes)
    record = case.document(name)
    if "log" in changes:
        record["jobs"][1]["log"] = changes.pop("log")
    files = {f"tree/{path}": text.encode() for path, text in case.tree.items()}
    return files | {"record.json": pretty(record | changes).encode()}


def committed() -> dict[str, dict[str, bytes]]:
    return {name: bundle(name) for name in (*CASES, *NEGATIVE)}


if __name__ == "__main__":
    for name, files in committed().items():
        oc_testing.write_tree(oc_testing.FIXTURES / "engineering" / name, files)
