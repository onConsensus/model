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
