# Retrieval

`oc retrieve` searches the exact sources listed by a research task. It returns
ranked locators and lineage. `ANSWERED` means the engine found permitted evidence.
Scientific support remains a separate claim or citation decision.

```bash
PYTHONPATH=src python -m oc retrieve tests/fixtures/synthetic/retrieval/answered \
  --query "leader quorum"
PYTHONPATH=src python -m oc retrieve tests/fixtures/synthetic/retrieval/stale \
  --query lease
```

The first command returns exit 0 with a result and its counter-evidence. The
stale bundle returns exit 4 with `NO_DECISION`. Exit 5 means every listed source
was denied or withdrawn.

## Scope and ranking

1. The task pins project, project source references, policy revision, audience,
   purpose and time. The policy must allow storage, indexing and local retrieval
   for each candidate span. Withdrawal, embargo, time, correction and any
   configured repository index are checked before ranking. A supplied
   `RepositoryIndex` must cover the exact revision and return the pinned bytes.
2. Paths, filenames, source IDs, digests and complete revisions match exactly.
   Catalog titles match with Unicode normalization and case folding. Supported
   bibliographic identifiers and aliases use the #8 identifier parser, which
   preserves distinctions such as arXiv revisions. An exact identity matches
   its own repository, path, revision and digest, even if another file has
   identical bytes.
3. SQLite FTS5 checks only authorized candidate rows. Admission and query share a
   tokenizer. BM25 statistics are calculated over the permitted candidate set.
   Optional local vectors and lexical matches are combined with reciprocal rank
   fusion. Exact matches take priority, and ties have a stable ordering.
4. The #7 graph view adds recorded contradiction and failed replication
   sources, including relevant links on earlier revisions. A bare dispute, a
   missing adverse locator, or a withheld adverse source produces
   `RETRIEVAL_COUNTEREVIDENCE_INCOMPLETE` and `NO_DECISION`. An unpinned legacy
   digest-only graph provider cannot establish completeness. The bundle graph
   input includes the #6 ledger for any recorded dispute resolutions.
5. The retriever repeats its scope check before releasing locators or recording
   its sanitized event. The prompt-text API rechecks the exact hits and needs a
   separate `transfer_hosted` grant if text will leave the machine.

A bundle holds `task.json`, `policy.json`, `reviews.json`, `catalog.json`,
`sources/` and optionally `graph.json`. Its task must request `retrieve` and
budget a tool call. Use catalog `metadata` to supply optional `title`,
`identifiers`, `domains`, `methodologies`, `assumptions` and `evidence_status`.
Catalog values are supplied by the authorized custodian and describe that
specific source. Supply an identifier alias only when it names the same edition.

Use `--revision` for one complete source revision, and `--domain`,
`--methodology`, repeatable `--assumption`, and `--evidence-status` for scientific
filters. Missing metadata fails a requested filter. Scientific filters constrain
ranked results; authorized counter-evidence can still appear after them.
Exclusion codes are request-level. Blocked titles, paths and counts are omitted.
The incomplete-counter-evidence code discloses only that a gap exists.

## Integration

- **Bibliography (#8).** Use an exact holding's `SourceRef` when admitting a
  paper. Preserve the bibliography's version under its own identifier rather
  than using a work-level ID as an alias for every edition. Exact title
  retrieval is a discovery feature.
- **Literature (#20).** Pass `LocalRetriever` and the matching task to the existing
  `Search` constructor. Its semantic candidates carry the same `SourceRef`
  objects as #8 holdings. Literature keeps its own ordering of bibliographic
  identifiers and presents supporting and opposing notes separately.
- **Citations (#21).** `LocalRetriever.read_locator(task, source, locator)` checks
  permissions, exact source revision and span digest before returning line
  bytes. Citation verification still needs the exact held edition and eligible
  extraction for page, section, theorem or table checks. Its human support
  decision remains separate from successful retrieval.

## Local models and cache

Embedders and rerankers are optional, caller-provided local objects. The engine
ships with no model or hosted vector client. The caller must enforce locality.
Each model embedding or reranking job needs explicit embed permission in
addition to the retrieval checks. Stored vectors are associated with the source span, model ID, policy and
embedding decision. Use a distinct model ID when the model or preprocessing
changes. Model-backed rankings are recomputed, so a warm cache still falls back
to lexical retrieval if an embedder is unavailable. Degraded orders are omitted
from the cache.

`Store()` is in memory. `Store(directory)` and the CLI's `--store` option keep
separate SQLite files by project and declared sensitivity in a private
directory. Within a checkout use an ignored `.oc/` or `var/` directory.
Compatible older stores gain new schema columns on open. Legacy text is
normalized only once it has been selected as an eligible candidate for a query.
Lexical ranking keys include the source generation, authorized candidates and
policy context. The generation covers exact source identities, span digests,
catalog metadata and current decisions. Snippets and answers stored through
`put_derived` carry audited parent digests. The generic cache binds whole
sources, so span-limited sources can be used in a trace without reusing a generic
cached answer.

| Event | Maintenance | Effect |
| --- | --- | --- |
| Source withdrawal | `Store.withdraw(digest, reason, at)` | Commits a tombstone, removes the source and its descendants, and resumes an interrupted purge on the next open |
| Correction | `Store.supersede(old, new, at)` | Drops the old vectors and derivatives. Earlier as-of retrieval can still use the old source |
| Policy or review changes | `Store.reconcile(gate)` or `--store DIR --reconcile` | Purges disallowed index content and metadata, reevaluates embeddings, and removes stale or affected snippets and answers |

Reads always apply current supplied policy, including against a warm store. Run
reconciliation after a policy, grant or review change with the policy and
audience authorized to maintain the whole directory. A narrower gate can delete
data the custodian is still permitted to keep. This is a local maintenance
operation. Purge does not reach copies delivered earlier, external caches,
backups, filesystem snapshots or physical storage blocks.

## Offline development benchmark

```bash
PYTHONPATH=tests:src python -m retrieval.benchmark
```

The fixed development set is eight invented documents and 20 queries. The
synthetic embedder maps a small set of terms to deterministic vectors. The
report includes recall at five, independently checked line-locator precision,
relevance precision, exact result set correctness and median query time.
Timing excludes corpus admission. These are development results on labeled
synthetic data. They establish neither scientific correctness nor performance
on the private research corpus.

## Scientific discovery and context

```bash
PYTHONPATH=src python -m oc retrieve tests/fixtures/synthetic/retrieval/answered \
  --query "How does the leader renew its lease, and what limitations were observed?" \
  --scientific --hops 2
```

Scientific mode recognizes mechanism, assumption, method, result and
limitation clauses. It removes common question scaffolding and searches
literal terms and a small auditable vocabulary. Complete alternative phrases
are matched against the permitted text. Domain restrictions limit the meanings
assigned to abbreviations. A standalone bibliographic identifier only matches
held identities. In scientific mode, a title can supply a candidate after
content matches, and a complete short phrase contributes to the content order.
Optional local embedding and reranking reuse the same
rights-gated pipeline. The public development reranker is a deterministic
phrase-ordering fixture.

A catalog may describe a held revision with `publication_stage` and
`facets`. A `reference` entry in metadata's `references` list names a
relation, an exact target `SourceRef`, the time the link was recorded, and
an optional exact locator. Examples of relations are `cites`, `version_of`,
`corrected_by`, and `retracted_by`. A correction or retraction notice is
itself a held publication with its own identity. The custodian uses
`Store.supersede` for corrected editions and `Store.withdraw` for sources
that must be removed. A document's text cannot create a reference, change
permissions or invoke a lifecycle operation.

At most three hops can follow catalog links, graph co-citations and claim
premises. Each returned route names its permitted parent by rank. The engine
stops at missing or ineligible intermediate sources. Scientific metadata
filters constrain the initial ranking. Related and adverse hits may span
other topics within the permitted task sources, while an explicit revision
filter applies to the whole request. At most `--limit` related documents are
returned beyond the ranked results. Counter-evidence is kept
outside that limit. The coverage report lists authorized candidate ranks by
requested facet, version stages and traversed routes. An empty facet means
evidence is missing from this report. `reference_gaps` means a traversed
reference could not be followed or the related-result limit was reached.
`claim_graph_checked` states whether the bundled claims adapter was used.
Coverage describes the supplied sources and graph, and cannot establish the
completeness of the scientific literature.

`LocalRetriever.context(found, max_bytes)` rechecks every source, its
permissions and exact line digest. It provides ordered, complete cited spans
within the UTF-8 text-byte budget and records how many passages were omitted.
Each passage is labeled `untrusted_data`; a consumer must keep that material
separate from instructions. Recorded adverse locators are returned verbatim
after verification, including when a locator crosses stored chunk boundaries.
A cache key cannot stand for a source digest. An old SQLite row identifier
cannot bind a vector to a different source after withdrawal.

## Compare scientific ranking modes

The offline benchmark also runs 12 public synthetic challenge queries,
including two with no relevant result, through plain and expanded lexical
search, hybrid search and a deterministic reranker. The corpus contains a
misleading title and an unauthorized near-match. All modes use the same
relevance labels, exact excerpt labels and top-five result cap.

```bash
PYTHONPATH=tests:src python -m retrieval.benchmark
```

MRR@5 and nDCG@5 average the ten cases with labeled relevant results.
Citation-locator precision covers every returned locator. Labeled citation
support checks that the independently specified quote occurs within a
verified returned span. The small public set can diagnose false positives and
lost terminology coverage. Model selection and generalization require a
larger, independently labeled authorized corpus with less predictable
paraphrases, competing meanings, hard negatives and versioned citations.

### Preserve scientific source blocks

`oc retrieve --structured-segments` builds an opt-in fresh index. It keeps
bounded display equations, fenced code and tables intact and indexes headings
and prose at line boundaries. Inline citations remain with their original
paragraph. Each span uses its exact original bytes, so a locator that spans
several blocks can still be checked. Anti-disclosure checks apply to complete
blocks before admission. An unclosed fence or a block above the line or byte
limit refuses that source instead of storing an incomplete section.

This mode handles common Markdown forms. It does not evaluate templates or
infer scientific relationships from notation. Use it without `--store`.
The default persistent index stays on its existing representation until a
separate generation migration is reviewed.

`PYTHONPATH=tests:src python -m retrieval.benchmark` compares the two
segmenters under the same scientific ranking modes and labels. On the fixed
12-query synthetic challenge both had recall@5 of 12/12 expected items,
16/16 valid locators, and 12/16 labeled citation support in all three modes.
MRR@5 was 1.0 in both configurations over the ten positive queries.
These fixtures show equivalent retrieval scores with intact source blocks.
They do not measure performance with an actual embedding model.
