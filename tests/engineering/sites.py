"""An invented site in the shape of the website. No name or text is from it."""

from oc.engineering.scan import StaticIndex
from oc.engineering.sources import DirectorySource
from oc_testing import Case, write_tree

SITE: dict[str, str] = {
    "_config.yml": """\
collections:
  posts:
    output: true
  authors:
    output: true
exclude: [README.md]
defaults:
  - scope:
      path: ""
    values:
      layout: "default"
  - scope:
      path: ""
      type: "posts"
    values:
      layout: "post"
""",
    "_layouts/default.html": """\
{% include head.html %}
{{ content }}
""",
    "_layouts/post.html": """\
---
layout: default
---
{% include byline.html %}
{% include {{ page.extra }} %}
""",
    "_includes/head.html": """\
<link href="/assets/css/main.css">
{% comment %}{% include never.html %}{% endcomment %}
""",
    "_includes/byline.html": "{{ site.data.people[page.author].name }}\n",
    "_includes/quiet.html": "never named directly\n",
    "_data/people.yml": "ada:\n  name: Ada\n",
    "_data/stats.json": "{}\n",
    "_authors/ada.md": "---\ntitle: Ada\n---\n",
    "_posts/2026-01-01-demo.md": "---\ntitle: Demo\nauthor: ada\n---\nText.\n",
    "_drafts/later.md": "---\ntitle: Later\n---\n",
    "index.html": """\
---
title: Home
---
{% for post in site.posts %}{{ post.title }}{% endfor %}
""",
    "stats.html": "---\n---\n{{ site.data.stats.total }}\n",
    "_sass/_base.scss": "body { margin: 0; }\n",
    "assets/css/main.scss": '---\n---\n// @import "ignored";\n@import "base";\n',
    "scripts/build_stats.py": '''\
"""Docstrings such as _data/people.yml are not dependencies."""

import helper
from pathlib import Path


def main() -> None:
    Path("_data/stats.json").write_text(helper.text())
''',
    "scripts/helper.py": "def text() -> str:\n    return '{}'\n",
    "scripts/test_helper.py": "import helper\n\nassert helper.text() == '{}'\n",
    "scripts/check.rb": """\
require_relative "lib/rules"
class Check
  def run
    File.read("_data/people.yml")
  end
end
""",
    "scripts/lib/rules.rb": "RULES = 1\n",
    "scripts/shot.js": """\
const page = require('./page');
// require('./gone')
async function shoot() {}
""",
    "scripts/page.js": "module.exports = {};\n",
    "go.mod": "module example.test/site\n",
    "tools/main.go": 'package main\n\nimport "example.test/site/tools/lib"\n\nfunc main() {}\n',
    "tools/lib/lib.go": "package lib\n",
    "methodology/demo/study.py": "N = 5\n",
    "methodology/evidence/old/scripts/helper.py": "import nothing_here\n",
    "README.md": "See `scripts/check.rb`.\n",
    ".github/workflows/check.yml": """\
name: check
on:
  pull_request:
    paths:
      - "scripts/**"
      - "!scripts/shot.js"
  push:
permissions:
  contents: read
jobs:
  lanes:
    runs-on: ubuntu-latest
    steps:
      - name: Check the site
        run: |
          # python3 scripts/shot.js
          ruby scripts/check.rb
  tests:
    needs: lanes
    if: needs.lanes.result == 'success'
    permissions:
      contents: none
    runs-on: ubuntu-latest
    steps:
      - run: python3 -m unittest discover -s scripts -p 'test_*.py'
      - run: node shot.js
        working-directory: scripts
""",
    ".github/workflows/build.yml": """\
name: build
on: [pull_request]
jobs:
  build:
    runs-on: ubuntu-latest
    steps:
      - run: bundle exec jekyll build
""",
}


def index_of(
    case: Case, changes: dict[str, str | None] | None = None, *, revision: str = "fixture:site"
) -> StaticIndex:
    files = {k: v for k, v in (SITE | (changes or {})).items() if v is not None}
    root = case.tempdir()
    write_tree(root, {name: text.encode() for name, text in files.items()})
    return StaticIndex(DirectorySource(root, revision))
