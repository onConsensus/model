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

## Workers

A job runs one allowlisted command against one exact source tree:

1. Authorize the command, role and lease.
2. Check the backend's isolation from inside a worker. **If any guarantee is
   not demonstrated, nothing runs** (`SANDBOX_ISOLATION_UNAVAILABLE`).
3. Check that the source is the tree the job names.
4. Run. The program sees `/src` (read-only), `/work` (scratch) and `/out` (results).
5. Kill every remaining process, then check the source again.
6. Refuse all output if any file is undeclared, missing, a link or a device.
7. For a proposal, check the lease again, then build the diff.
8. Store outputs under their digests, read them back, and write a receipt.

A refusal before step 4 is an error and nothing ran. After that there is always
a receipt: `COMPLETED`, `FAILED`, `TIMED_OUT`, `CANCELLED` or `REJECTED`. Only a
`COMPLETED` job has artifacts.

The receipt holds no program output, only its digest, because output can quote
the source. The text stays in the local `state` directory.

### Isolation on Linux

`NamespaceBackend` uses unprivileged user, mount, PID, network, IPC and UTS
namespaces. It needs no container engine, daemon or root.

| Guarantee | How |
|---|---|
| `non_root`, `no_capabilities`, `no_new_privileges` | Runs as `nobody` with every capability dropped and nested namespaces disabled |
| `read_only_source`, `hidden_host_files` | A new root with only `/usr`, the Python prefix and `/src`, all read-only |
| `no_network` | An empty network namespace. Not even loopback is up |
| `private_processes` | Its own PID namespace. When its first process ends, the kernel kills the rest |
| `resource_limits` | CPU, memory, processes, open files, file size and total scratch and output space |

Scratch and output live in memory, so cleanup does not depend on deleting
files. If the host process is killed, the worker dies with it.

Check a machine:

```bash
PYTHONPATH=src python -m oc sandbox probe
```

Ubuntu 23.10 and later forbid unprivileged user namespaces by default. There,
as root, on macOS and on Windows, the probe fails and jobs are refused. On a
Mac, run jobs in a Linux virtual machine. Whether to relax the Ubuntu setting on
a workstation is the owner's decision; an AppArmor profile for one interpreter
is narrower than the system-wide switch that CI uses on its disposable runner.

### Known limits

- The worker shares the host kernel. This does not contain a kernel exploit, so
  do not run hostile code in it. There is no system call filter yet.
- The memory limit applies to each process. The ceiling for a job is
  `memory_bytes × processes` plus scratch and output.
- `/usr` is visible to the worker. Do not keep secrets there.
- A worker can read the CPU model and similar hardware facts.
- `oc sandbox run` offers one command, `python.unittest`. Adding a command is a
  reviewed code change.

### Read-only reviewers

`ReviewerView` gives a reviewer the status, artifacts and proposal of a job,
each checked against its digest. It has no method that writes. Reviewers can
submit test jobs under their own role but not jobs that propose changes.
