# Citations

`oc.citations` checks that a footnote names a real source, the right version and
an existing place, and that quoted words stand there. Refers to
[#21](https://github.com/onConsensus/model/issues/21).

```bash
PYTHONPATH=src python -m oc citations check tests/fixtures/synthetic/citations/article.md tests/fixtures/synthetic/citations --policy tests/fixtures/synthetic/citations/policy.json --as-of 2026-03-01T00:00:00Z
```

```bash
PYTHONPATH=src python -m oc citations survey ../website --revision <commit> --as-of 2026-12-20T00:00:00Z
```

Exit codes of `check`: `3` a mismatch, `4` something is open, `0` nothing is
open, which needs a recorded human decision for every citation.

## Separate questions

| Check | Asks |
|---|---|
| `identity` | Does the address name one known work? A title alone never does |
| `version` | Is it one version, and has it been corrected, replaced or retracted? |
| `attribution`, `date` | Do the stated names and year agree with the record? |
| `access` | Do we hold this exact version, may we read it, and is its text current? |
| `place` | Does the page, section, theorem, figure or table exist? |
| `quotation` | Do the quoted words stand at that place? |
| `value` | Do the sentence's numbers stand in the cited table? |

`outcome` is the most serious finding: `mismatch`, `wrong_version`,
`inaccessible`, `pending_interpretation` or `verified_locator`.

**None of these says that the source supports the sentence.** `support` stays
`pending` until the review area holds a `scientific_review` decision for exactly
this sentence, version, source digest and place. Any change needs a new one.

## Quotations

- Runs of white space count as one space. Quotation marks, hyphen characters,
  ligatures and soft hyphens are equalised. A word split at a line end is joined.
- Words, case, dashes and other punctuation must agree. A comma or full stop at
  the very end may belong to the article.
- `…` or `[…]` stands for omitted words within one place. `[insertion]` stands
  for changed ones. The result then says "with omissions".
- The website's standards allow light grammar edits. The check does not judge
  them: any other word is a mismatch for a person to look at.
- Quoted words count as a quotation of the footnote that follows directly. Longer
  quoted passages without one are listed as `CITATIONS_QUOTE_UNCITED`.

A `Quotation` can only be made by `SourceText.find`, from words that are in the
text of a held copy. Notes and model output have no way to become one. Words
that repeat a recorded note are `CITATIONS_QUOTE_IS_INTERPRETATION`.

The matched words appear in the dossier only if the rights area allows
`redistribute` for that copy. Otherwise it holds the place and a digest.

## Source texts

`source_text.schema.json` holds the text of one held copy by place. `complete`
lists the kinds that were indexed without gaps. Only for those is a missing
place a mismatch. A text from a scan can never disprove a quotation.

## Result at the pinned website commit

`407419843836b239379ecd340e358ed49fcc5aee`, 57 pages visible on 20 December
2026: 224 cited links. No source text was available, so 223 are `inaccessible`
and one links to our own annotation on purpose. No name or year contradicts the
paper records. 35 quoted passages have no footnote. Many are examples the author
wrote, which only a person can tell.

An earlier version of the reader reported four mismatches there. All were wrong:
it took prose before a link for names. Those cases are now tests.

## Limits

- Text extraction from a PDF is not part of this area.
- The reader knows the publication's Markdown, not all Markdown.
- The page numbers in a source text are the numbers printed on the pages.
- Claims (#7) are not connected yet. A sentence is identified by its digest.
