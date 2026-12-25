# Bibliography

`oc.bibliography` says which work, which version of it and which copy a source
is. It keeps every conflict and never chooses. Refers to
[#8](https://github.com/onConsensus/model/issues/8).

```bash
PYTHONPATH=src python -m oc bibliography identify "https://doi.org/10.1145/3149.214121" "arXiv:1803.05069v6"
```

```bash
PYTHONPATH=src python -m oc bibliography resolve tests/fixtures/synthetic/bibliography --as-of 2026-03-01T00:00:00Z
```

```bash
PYTHONPATH=src python -m oc bibliography papers ../website --revision <commit> --as-of 2026-03-01T00:00:00Z
```

Exit code `4` means that `review` holds questions for a person.

## Work, version, copy

| Level | Example | Joined by |
|---|---|---|
| Work | the paper, whichever edition | a shared identifier, or an explicit statement by a provider or the site |
| Version | `arxiv:9912.00001v2`, `doi:10.5555/tide.2025.7`, `doi:…#accepted` | its own identifier |
| Copy | one address of one version | its normalized address |

- Version kinds: preprint, revised preprint, accepted manuscript, published,
  later edition, standard, technical report, unknown.
- A shared title joins nothing. It becomes `BIBLIOGRAPHY_POSSIBLE_DUPLICATE`,
  and only when an author is shared too.
- OpenAlex groups copies by an algorithm. Its group is a question, not a link.
- A stated link between records without any shared author is refused.
- A correction or retraction notice is a work of its own. The version it
  concerns carries the notice.
- `#accepted` and `#submitted` name copies whose text differs from the record.

## Fields

Each value lists the responses that state it, with digest, retrieval time and
position. `state` is `single`, `agreed` or `conflict`. Comparison ignores case,
accents and given names; dates compare by year. Different venue names always
conflict until a person lists them in `venue_aliases`.

Peer review is `unknown` unless a response describes the review itself. A venue,
a journal reference or the kind `published` is not evidence of it.

Licences are what a provider states. Whether we may use a copy is a separate
question to the rights area (`Library.permission`), and without a held copy the
answer is `UNKNOWN`.

## Providers

| Reader | Format |
|---|---|
| `crossref`, `openalex`, `dblp`, `rfc_editor` | the provider's JSON |
| `arxiv` | Atom |
| `eips` | the preamble of an Ethereum proposal |
| `publisher` | `citation_*` tags of a landing page |

There is no network code. `captures.json` lists responses that a person saved.
`providers.json` holds our own conservative limits for later live use. They are
not a reading of any provider's terms. `Gate` refuses each request until a
person records a review date in `terms_reviewed`.

Abstracts are never copied or rebuilt. Only `present` or `missing` is recorded.

## Notes

`notes.schema.json` holds method, assumption, scope, result, limitation and
artifact notes. Each needs a known version, an exact place and the digest of the
held copy. Text written by a machine must be `INFERRED`, so it stays an
interpretation.

## Result at the pinned website commit

`407419843836b239379ecd340e358ed49fcc5aee`: 44 papers, 40 with a DOI. Four have
only an address (Bitcoin, PBFT, Paxos Made Simple, Raft) and are listed for
review. Two name an arXiv paper with no revision.

## Limits

- The fixtures are invented responses in each provider's format as we know it.
  No reader has been run on a live response.
- Other standards bodies have no reader. Their identifiers are recognised, and
  their metadata can come through Crossref.
- A DOI inside an address counts only on known publisher sites.
- Different works by one author under one title need a person, as intended.
