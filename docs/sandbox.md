# Sandbox

`oc.sandbox` lets one writer at a time propose a change, and lets checks run
without access to credentials, the network or a mutable checkout.
Refers to [#12](https://github.com/onConsensus/model/issues/12).

## Leases

A lease names a task, repository, base revision, writer, set of paths and
expiry. `LeaseStore` keeps leases in one local SQLite file. A proposal job
also needs a lease bound to the exact core task digest. If an older lease has
no task digest, the writer can release it and acquire a bound lease.

- Two active leases may not cover overlapping paths in one repository. The
  comparison ignores case and Unicode form, as some disks do.
- The same writer asking twice is refused too, since it may be two processes.
  It continues with `renew` and its token.
- A lease lasts at most 8 hours. It ends **at** its expiry and cannot be revived.
- Tokens only grow. Call `verify` with the token immediately before accepting
  work, so a writer that stalled past its expiry cannot overwrite its successor.
- The store refuses a time earlier than the latest it has seen. Workers
  check the lease using the host clock before execution and again before
  retaining a proposal. A trusted controller can supply fixed times for
  deterministic tests.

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

`tree_digest` covers the paths, executable bits, link targets and file bytes.
For authorized jobs, the source directory must be a regular-file snapshot
containing exactly the task's source references at one revision. The worker
checks permissions before reading the tree, and checks file digests against the
references before starting. Stage the authorized files in a separate directory
without Git metadata or links. The caller attests that the snapshot came from
the referenced revision.

## Commands

A task names an allowlisted command and fills typed parameters. It cannot
supply a program, a flag or shell text. The allowlist has unique IDs and
a fixed absolute executable for each command. Only `Origin.TASK` may start
a command. Requests originating from a document or a model reply are
refused before isolation setup.
`find_instructions` flags known forms of embedded instructions for a person to
look at. It is a hint, not a protection.

`author` and `operator` may run commands that propose changes. All other roles
are read-only. `TaskAuthority` matches the task digest, role, time, tool and
wall-clock budget. It consults the #5 evaluator for local retrieval and storage
because worker streams and artifacts can quote the source. When the rights
policy depends on human grants, supply the #6 ledger. In-process integrations
that omit `TaskAuthority` must perform equivalent checks before calling the
worker. Role and writer authentication belong to the controller.

## Archives

`read_archive` reads ZIP and TAR in memory. It refuses escaping paths, links,
devices, file and directory collisions, and nested archives. ZIP supports
stored and deflated members. TAR supports raw, gzip, bzip2 and XZ streams,
including an expanded container budget that accounts for headers and metadata.
Declared and read member sizes must agree. Malformed compressed inputs return
a reason code. EPUB and Office files are ZIP archives, so one of those inside an
archive counts as nested.

## Proposals

`build_proposal` compares a writer's files with the source and returns a diff
that `git apply` accepts. It never applies one. It refuses paths outside the
lease and paths in `PROTECTED`: study protocols, oracles, results, evidence,
embargoes, signatures, timestamps, visual baselines, licences and workflows.
Oracle protection includes files anywhere below an oracle directory. A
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
8. Check the combined size of streams, outputs and the proposed diff before
   retaining artifacts. Store the outputs under their digests, read them back
   and write a receipt. A reviewer has no write method and can read only
   artifacts that the receipt lists.

A refusal before step 4 is an error and nothing ran. After that there is always
a receipt: `COMPLETED`, `FAILED`, `TIMED_OUT`, `CANCELLED` or `REJECTED`. Only a
`COMPLETED` job has artifacts.

The receipt holds no program output, only its digest, because output can quote
the source. The text stays in the local `state` directory.

### Job state and recovery

The CLI reserves each job ID in a private local journal. The journal stores a
job digest before dispatch and a checked receipt when the controller finishes.
An interrupted ID has no terminal receipt and cannot be reused. It must not be
taken as proof that any output was accepted or any process was reaped. After
checking cleanup and recovering any expired lease, the controller can
authorize a new job ID. An outcome refused before a terminal receipt can also
leave this conservative interrupted state.

```bash
PYTHONPATH=src python -m oc sandbox run JOB.json --task TASK.json --policy POLICY.json \
  --source SOURCE --scratch SCRATCH --artifacts ARTIFACTS --state STATE
PYTHONPATH=src python -m oc sandbox status JOB_ID --state STATE
```

These four directories must exist and be separate. The CLI currently offers
only the `python.unittest` check. Its task, policy and any `--reviews` ledger
come from the trusted local controller. The synthetic example is under
`tests/fixtures/synthetic/sandbox`.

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
- CPU and memory limits apply per process. The wall-clock limit covers the
  worker as a whole. Scratch and output mounts have separate space budgets;
  each file and captured stream is additionally capped by the smaller budget.
- The worker sees read-only trusted runtime directories such as `/usr` and the
  interpreter prefix. The operator must keep credentials, sockets, and other
  host-only material out of these directories. The normal host user, service
  and configuration paths are outside the worker root.
- A digest proves that a retained receipt or artifact still has its recorded
  bytes. It does not authenticate its author. Raw streams stay in local state
  and can contain source text. An interrupted storage operation can leave
  unreferenced content-addressed blobs; recovery never treats them as outputs.
- A worker can read the CPU model and similar hardware facts.
- `oc sandbox run` offers one command, `python.unittest`. Adding a command is a
  reviewed code change.

### Read-only reviewers

`ReviewerView` gives a reviewer the status, artifacts and proposal of a job,
each checked against its digest. It has no method that writes. Reviewers can
submit test jobs under their own role but not jobs that propose changes.
