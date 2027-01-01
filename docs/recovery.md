# Recovery

`oc.recovery` reconciles local historical-register exports. Candidates are
proposals for the custodian. The CLI writes private reports locally when
requested.

```bash
export PYTHONPATH=src
fixture=tests/fixtures/synthetic/recovery/mixed
python -m oc recover "$fixture" --profile "$fixture/profile.json" \
  --reviews "$fixture/reviews.json" --as-of 2026-01-15T12:00:00Z
```

Exit 0 means the CLI completed a dry run against the confirmed profile. Exit 4
means `PENDING_REGISTER_LOOKUP` and exit 3 means the input was refused.

**Real register status remains `PENDING_REGISTER_LOOKUP`.** The headers, IDs,
custodian and review ledger in these fixtures are invented. The fixtures
exercise the register-confirmation rules locally.

## Identify the authoritative register

1. Ask the custodian to identify the register and provide a pinned export or
   authorized read-only access.
2. Prepare a private profile containing the project, custodian, register ID and
   version, both stable tab IDs and titles, and the exact headers (19 resource
   and 10 evidence columns in order). The role map records which column carries
   each meaning. The optional `topics` role identifies an existing topic
   column. The profile also lists known registers of other projects to exclude.
3. The named custodian records a `register_confirmation` in the review ledger
   for the exact profile digest (see [review.md](review.md)). Changing the
   profile requires fresh confirmation.
4. Describe each pinned export in `batch.json` with its file revision, export
   time and both tab IDs and payload digests. Run `oc register` on those
   manifests with the same profile, review and time flags. It checks matching
   exports against their actual CSV digests and header order. Two distinct
   matching exports leave the choice unresolved.

The importer checks identity and both headers before joining records. Exports
with old manifests or profiles lacking stable tab IDs remain pending until the
custodian supplies and confirms them. A manifest is a declaration of origin.
The importer verifies the available sheet bytes and records the declared file
digest. Verifying the original workbook requires the original bytes.

## Reconciliation

Every row gets one outcome, so
`received = candidate + duplicate + pending + rejected`. A missing sheet has
`null` counts.

| Outcome | Meaning |
| --- | --- |
| `candidate` | Ready for custodian review |
| `duplicate` | Identical ID and row, or a listed alias with matching source and claim |
| `pending` | Needs a decision or missing evidence |
| `rejected` | Cross-project or malformed input |

The private report preserves row numbers, original IDs, aliases, author, UTC
timestamp, raw row digests and correction links. It records file and tab
provenance and preserves declared revision, URL and digest for each described
source. Resources, historical studies and scientific evidence have typed
metadata. Destinations keep studies, research leads, release receipts and
sources distinct. The five domain labels come from a fixed vocabulary applied
to existing topics, titles, statements and results. An empty list means no
label was found.

Rows with conflicting IDs or aliases, disputes, unresolved revisions, broken
corrections or orphan evidence are quarantined. Evidence named in a Result
cell must resolve to the same resource or a known alias. Pending evidence and
correction targets propagate to dependent rows. Rejected cross-project contents
are excluded from joins and the report retains their row locations and digests.

Batch keys bind project, register, file revision and the tab payload digests.
Repeating a confirmed import with the same private state proposes no new
candidate for its previously recorded candidates. Earlier dry runs provide
history only within the confirmed profile and as-of boundary. Counts of
accepted records and the last verified readback are both `null` while the
custodian's acceptance and readback receipts are unavailable.

## Readiness and privacy

With `--state`, the full report includes per-record retrieval and training
readiness. Both are blocked until the relevant rights, source verification
and authoritative readback exist. A dry-run candidate grants no downstream
permission. A row can be useful for locating missing material while still
being blocked for either use.

Store full reports in a private directory outside a Git checkout or under
the repository's ignored `.oc/` or `var/` directories. The terminal receipt
contains counts, digests and reason codes. Even counts can be sensitive.
Keep real exports, profiles and reports out of Git.

## Read-only Drive staging

`oc.recovery.drive.stage_drive` takes a caller-supplied `DriveReader`. After
verifying the named custodian and tab IDs from the confirmed profile, it asks
for one exact spreadsheet revision, verifies its identity and tab headers, and
returns an in-memory batch and CSV bytes for `dry_run`. The Drive digest binds
the captured tab payloads and metadata. No credentials, Google client, live
connector or Drive mutations are needed for the mocked tests. A real connector
requires custodian authorization and evidence that it can export the requested
revision. It must report an unavailable revision instead of falling back to
the current workbook.

## Offline checks

```bash
python -m unittest discover -s tests/recovery -t tests
python -m unittest discover -s tests
```

The tests cover repeat imports, source and sheet mismatches, wrong owners,
two aliases, contradictory identifiers, wrong-resource and orphan evidence,
broken corrections, and redaction. Source claims and domain labels remain
unreviewed. These checks do not qualify the research or authorize an import.

## Historical snapshots and schema mapping

Recovery binds each observation to a confirmed profile, the stable workbook
and tab IDs, the export time, file revision, and payload digests. A newer
observation must have a later export time. An older export, a distinct
revision with ambiguous ordering, or a revision that reappears with different
bytes returns `PENDING_REGISTER_LOOKUP` without proposing rows. Only prior
confirmed dry-run observations in the same scope enter reconciliation.

`profile_delta(before, after)` produces a field map for two profile revisions.
A rename or reorder can be mapped when roles, unused column labels, tab IDs,
and register scope still agree. Changes to semantics, evidence prefixes or
authority remain unresolved. The original profiles, headers and row digests
are preserved. Each row also carries a digest of its mapped role values and
unmapped columns, so moving a column does not change the row's mapped
identity. Both profiles need explicit custodian confirmations before history
can supply a cross-schema comparison. Older reports without a mapped digest
remain readable and require review when their original bytes differ.

The private report preserves exact evidence, correction and supersession
links. Shared ambiguous aliases, contradictory outcomes, and fuzzy title
matches go to review. A bounded token index proposes matches from Unicode
normalized titles using overlap. Its suggestions never create identities
or merge records. Domain classification covers AI, cryptography, governance,
consensus, mathematics and distributed systems. Labels describe metadata.
They do not certify its scientific relevance.

## Incremental plan and coverage

These commands exercise the invented lifecycle fixture. Use a private local
state directory outside version control.

```bash
export PYTHONPATH=src
example=tests/fixtures/synthetic/recovery/lifecycle
state=/path/to/private/state
python -m oc recover "$example/earlier" --profile "$example/earlier/profile.json" \
  --reviews "$example/earlier/reviews.json" --as-of 2026-01-15T12:00:00Z --state "$state"
python -m oc recover "$example/later" --profile "$example/later/profile.json" \
  --previous-profile "$example/earlier/profile.json" --reviews "$example/later/reviews.json" \
  --as-of 2026-01-15T12:00:00Z --state "$state" --plan --coverage
```

The plan compares the latest eligible observation with the incoming export.
It distinguishes unchanged rows, previously observed rows, candidate rows,
rows needing review, and previously seen identifiers unobserved in this
export. An unobserved identifier never implies deletion. The state directory
contains immutable dry-run observations, with an atomic publication step.
Interrupted staging files are ignored on retry. Only aggregate counts go to
the terminal.

Coverage counts declared source pins, evidence-link completeness and
quarantine reasons by the supplied metadata. Domains with declared sources
are marked `VERIFICATION_MISSING` until independent verification exists.
Domains without declared sources are marked `NO_DECLARED_SOURCE`. The
verified-source count remains unknown. Retrieving or training on a recovered
record still requires purpose-specific rights and authoritative readback.

## Version-aware Drive connectors

An optional `DriveVersionReader.captured_revisions(file_id)` lists exact
revision captures only for the confirmed spreadsheet. Recovery checks the
inventory for conflicting identities, future captures and malformed digests.
Pass the selected `DriveRevision` to `stage_drive(..., expected=pin)` to
compare the returned capture's identity, tab contents and export time.
The `capture_digest` binds the identity and captured tabs. The existing
batch digest preserves the tab-capture format used in earlier local reports.
A connector authenticates the remote origin and access independently.
The tests use only mocked reads.

Run the synthetic incremental benchmark with:

```bash
PYTHONPATH=tests:src python -m recovery.benchmark --timing
```

### Reconcile a custodian-retained revision

A private capture directory can serve as the read-only Drive connector when
the custodian supplies an export of an exact workbook revision. This path
never queries a mutable workbook. It first verifies the register profile and
the named custodian's confirmation. It then verifies the custodian-supplied
SHA-256 of `inventory.json` before selecting exactly one revision. The
`capture_inventory` contract lists the register identifier and, for each
capture, its revision, export timestamp, Drive capture digest, relative
`batch.json` path and exact manifest digest. Each batch points to its two
relative tab exports. All manifest and sheet bytes are verified before the
existing reconciliation and readback gates are applied.

```bash
PYTHONPATH=src python -m oc recover-capture /private/retained-captures \
  --profile /private/register-profile.json --reviews /private/register-reviews.json \
  --as-of 2026-03-03T00:00:00Z --revision "$APPROVED_REVISION" \
  --inventory-digest "$CUSTODIAN_INVENTORY_DIGEST" \
  --state /private/recovery-state --coverage --plan
```

The terminal receipt contains the revision capture and inventory digests,
aggregate counts and reason codes. Missing custody, inventory or revision
leaves the lookup pending. Changed bytes, cross-project data and unsafe paths
are refused. Historical captures, receipts and even metadata may be private.
Supply them outside the public checkout. The capture digest establishes
integrity of the supplied export. The custodian still must authenticate its
origin and authorize any downstream use. The automated tests use invented
captures and confer no approval to read the real Drive register.
