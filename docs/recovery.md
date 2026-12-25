# Recovery

`oc.recovery` compares an export of the historical register with what is already
known and reports what could be imported. It reads files on this machine. It
creates no register, allocates no identifier and writes nothing back.

```bash
PYTHONPATH=src python -m oc recover tests/fixtures/synthetic/recovery/mixed --profile tests/fixtures/synthetic/recovery/mixed/profile.json --reviews tests/fixtures/synthetic/recovery/mixed/reviews.json --as-of 2026-01-15T12:00:00Z
```

Exit codes: `0` dry run of the confirmed register, `4` `PENDING_REGISTER_LOOKUP`,
`3` refused.

> **Status: `PENDING_REGISTER_LOOKUP`.** No authoritative register has been
> verified. Everything in this repository is synthetic, including the 19 and 10
> column headers in the fixtures. The real headers have to come from the
> custodian.

## Finding the canonical register

1. The custodian names the register and exports it, or gives read-only access.
   A similar title, a recent date or a link in another document proves nothing.
2. Someone writes a private **profile**: project, custodian, register ID and
   version, both sheet titles, the 19 resource and 10 evidence headers in exact
   order, which header carries which meaning, and the registers of other
   projects to exclude.
3. The custodian checks the profile and records a `register_confirmation` for its
   digest (see [review.md](review.md)). Any later edit makes that stale.
4. Write one `batch.json` for each export found, then run `oc register`. It succeeds
   only if exactly one export matches the confirmed profile. Two different
   matches are as unresolved as none.

Until then every report says `PENDING_REGISTER_LOOKUP`. `accepted` and
`last_readback` are always `null`: this tool cannot accept a record or write one.

## What a dry run decides

Every row gets one outcome, so
`received = candidate + duplicate + pending + rejected`. A missing sheet has
`null` counts, not zero.

| Outcome | When |
|---|---|
| `candidate` | Complete, and nothing contradicts it |
| `duplicate` | The same ID with the same bytes, or a listed alias with the same source and claim |
| `pending` | A person has to look: missing or colliding ID, dispute, broken or circular correction, unknown revision, orphaned evidence |
| `rejected` | Another project's row or register, or the wrong number of cells |

- **Identifiers** are kept exactly as written, with the row number, author, time
  and a digest of the raw row. IDs that differ only in case, spaces, `_` or `-` wait.
- **Colliding IDs:** every version waits. Choosing the first or last would be a guess.
- **URLs:** a URL says where something was found. Two rows with one URL are the same
  source only if revision and digest also agree, and the same record only if the
  claim agrees too. Without a revision or digest the later row waits.
- **Corrections** wait while their target waits.
- **Changed headers or another version** hold every row. No column is guessed.

A batch key covers the project, register, file revision and sheet contents. With
`--state`, a second import of the same batch proposes no candidate.

## Privacy

The full report holds original identifiers. It is written only with `--state`, to
a directory outside any Git checkout or under the ignored `.oc/` or `var/`. The
terminal shows a receipt with counts, reason codes and digests. Counts may still
be sensitive, so the owner decides whether to share one. Never commit a real
export, profile or receipt here.

## Limits

- Reads CSV exports. There is no Drive adapter, because the register's identity
  and access are not settled.
- `oc` compares what the manifest declares. It cannot tell whether the person who
  made the export told the truth about its origin.
- If the real register does not have 19 and 10 columns, that is a contract change
  to discuss, not a setting.
