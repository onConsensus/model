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
