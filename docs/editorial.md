# Editorial review

`oc.editorial` shows an editor where one piece stands and what is missing. It
reads recorded receipts and a snapshot of the publication. It writes no text,
approves nothing, opens no pull request and publishes nothing. Refers to
[#26](https://github.com/onConsensus/model/issues/26).

```bash
PYTHONPATH=src python -m oc editorial review ../website --revision <commit> <draft.md> <piece.json> --as-of 2026-12-20T00:00:00Z --citations <dossier.json> --factcheck <queue.json> --text <new-report.md>
```

```bash
PYTHONPATH=src python -m oc editorial survey ../website --revision <commit> --as-of 2026-12-20T00:00:00Z
```

Use `--review-ledger` to read exact human decisions from the local review ledger.
Use `--literature` with a local `oc literature search` result at the same cutoff
to add reading leads and unread versions. The checklist records its digest and
leaves the reader to consult the source matrix for scope, rights and evidence.

Exit codes of `review`: `3` something is against the standards, `4` a stage is
open, `0` every stage is done.

## Twelve stages

| Stage | Owner | Complete by |
|---|---|---|
| `brief` | editor | a brief written by a person |
| `dossier`, `outline` | author | a record for this exact brief |
| `draft` | author | a record for this exact draft |
| `technical_review` | scientific reviewer | a `scientific_review` receipt |
| `fact_check` | anyone but an author | a record for this exact draft |
| `editorial_review` | a second editor | an `editorial_acceptance` receipt |
| `author_decision` | author | a record |
| `publication_pr`, `checks`, `release` | author, automation, release owner | what someone observed |
| `monitoring` | editor | a record that expires |

- Each stage is complete only by its own evidence. Green checks are never a review.
- Evidence names a digest. One changed letter in the draft makes everything after
  the outline `outdated`.
- A machine completes no stage except `checks`. A second account or a machine
  shares the independence of the person who controls it.
- `editorial_sole_owner` does not complete `editorial_review`. Section 01 of the
  standards asks for a second editor also for the editor's own writing.
- The latest record for each person, stage and exact subject takes precedence.
  A current refusal by an author or fact checker keeps that stage open.
- An observed publication is checked against the decisions in force when it
  occurred. Subsequent approvals can complete current stages separately.

`readiness` answers four questions separately: is the draft ready, is it
reviewed, has the author approved it, is this version published? `label` is
`proposed` until someone saw this version merged.

## Findings

| Against the standards, blocks the stage whoever approved it | |
|---|---|
| Generated text or analysis under a byline | recorded as such, or the draft says so |
| Generated or unverified quotation | from the [citation](citations.md) dossier |
| Ambiguous attribution or byline | "experts say" without a source, unexplained anonymity, no single known author, another author than in the snapshot |
| Machine art without a label | the caption must say "AI-generated" |
| Embargoed text in public | a preview, pull request or page |
| Released without approval | |

Missing disclosures, disclosures older than six months, unknown origin of text or
images, and an active embargo keep a stage open. Two findings are for the editor
to judge, and an acceptance of the exact draft settles them: a possible conflict
of interest, and quoted words without a source. They stay visible.

A report never shows an embargo's date or reason. An unreadable or ambiguous
embargo register leaves release open. Quotation checks with unavailable source
text and unresolved fact-check items also stay open.

## Suggestions

Related coverage, papers that related pieces cite, reading lists and series that
hold them, similar titles, and glossary questions. They name addresses and shared
subjects. Pieces a reader cannot see are named only as possible duplicates.

## Inputs

`piece.json` is written by people and holds digests, not private text. It can
carry imported review receipts until the review area
([#6](https://github.com/onConsensus/model/issues/6)) is merged. Any core
`ReviewRegistry` works in its place, and `oc.review` was tried.

## Result at the pinned website commit

`407419843836b239379ecd340e358ed49fcc5aee`, 20 December 2026:

- All 104 pieces that readers cannot see yet describe themselves as prepared by or
  with AI. None of the 13 visible ones does. Under section 06 the 104 need a
  human-written edition first, which their own notices also say.
- The author record behind all 117 pieces has no disclosures. Section 03 requires
  them.
- 5 visible pieces show an image without a recorded origin.

No receipts were available, so every stage of every piece is unknown.

## Limits

- Generated text is found only if someone recorded it or the draft says so. No
  attempt is made to detect it by style.
- Names in disclosures are matched as words. A mention is not a conflict.
- The recorded history is trusted. This area does not check that a receipt exists.
- Review receipts have no type for an independent fact check. It is a record here.

## Technical dossier and correction history

Pass `--technical` to attach the output of `oc factcheck dossier`. The report
checks its draft digest and cutoff, and includes a summary of the checks and
their line numbers in the Markdown view. Outstanding findings or a stale
dossier keep technical review open. The existing citation dossier still
checks quotations, and the scientific reviewer must provide the exact human
decision.

Pass `--corrections` with a local correction record to check the draft digest
against its recorded dependencies. An unrecorded or changed basis reopens fact
checking. An observed past release is preserved. The report exposes the
reason code without copying the correction reason or embargo detail.

Related-work discovery skips ambiguous glossary aliases, and a series must
be visible to be included in the reading suggestions. The Markdown report
shows the evidence gap codes recorded for imported literature candidates.
