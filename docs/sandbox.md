# Sandbox

`oc.sandbox` lets one writer at a time propose a change, and lets checks run
without access to credentials, the network or a mutable checkout.
Refers to [#12](https://github.com/onConsensus/model/issues/12).

## Leases

A lease names a task, repository, base revision, writer, set of paths and
expiry. `LeaseStore` keeps leases in one local SQLite file.

- Two active leases may not cover overlapping paths in one repository. The
  comparison ignores case and Unicode form, as some disks do.
- The same writer asking twice is refused too, since it may be two processes.
  It continues with `renew` and its token.
- A lease lasts at most 8 hours. It ends **at** its expiry and cannot be revived.
- Tokens only grow. Call `verify` with the token immediately before accepting
  work, so a writer that stalled past its expiry cannot overwrite its successor.
- The caller supplies the time. The store refuses a time earlier than the
  latest it has seen.

A lease coordinates writers that use the store. It does not isolate anything:
a process that ignores it can still write to a shared checkout.

## Boundaries

`Layout` names four directories, none inside or linked to another:

| Directory | Use |
|---|---|
| `source` | The pinned input. Only ever read |
| `scratch` | The writer's own checkout |
| `artifacts` | Verified output |
| `state` | Leases and receipts. Never shown to a worker |

`tree_digest` covers every path, executable bit, link target and byte, so equal
digests before and after a job show that the source did not change.

## Commands

A task names an allowlisted command and fills typed parameters. It cannot
supply a program, a flag or shell text. Only `Origin.TASK` may start a command:
text from a document or a model reply is refused whatever it says.
`find_instructions` flags known forms of embedded instructions for a person to
look at. It is a hint, not a protection.

`author` and `operator` may run commands that propose changes. All other roles
are read-only.

## Archives

`read_archive` reads ZIP and TAR in memory and refuses the whole archive if any
member leaves it, is a link or device, repeats a path, is itself an archive, or
expands past the limits. EPUB and Office files are ZIP archives, so one of
those inside an archive counts as nested.

## Proposals

`build_proposal` compares a writer's files with the source and returns a diff
that `git apply` accepts. It never applies one. It refuses paths outside the
lease and paths in `PROTECTED`: study protocols, oracles, results, evidence,
embargoes, signatures, timestamps, visual baselines, licences and workflows. A
task can protect more paths, not fewer.

Deletions, binary files and CRLF files are not supported. A person makes those.
