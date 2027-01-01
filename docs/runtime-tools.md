# Public scientific tool dispatch

The dispatcher consumes the typed proposals returned by
`oc.runtime.streaming.collect`. The operator constructs a `PublicToolPolicy`
for one exact public v1 task and repository revision. Its admitted call set
contains pairs of tool names and SHA-256 digests of canonical public
synthetic arguments. The model supplies neither the policy nor its allowed
call set. An evidence reference on the task binds its context. The three
handlers only use approved inline inputs and open no referenced files.

- `formal.evaluate` checks a finite expression under explicit assumptions and
  the tool operation budget. A contradictory assumption or unknown result is
  preserved.
- `consensus.change` compares bounded synthetic majority memberships of at
  most eight identifiers per set. It reports intersection and a possible
  disjoint pair, with the original scope limitation from the consensus tool.
- `systems.count` applies an explicit rule to invented ballots, keeping
  recorded ties and unresolved outcomes.

`dispatch_public_tools` checks the task, tool budget and argument schemas
before executing any call. It returns results with the exact implementation,
task, arguments and result digests. `verify_public_tools` reruns the same
admitted calls. Rehashing an altered result cannot make the altered result
pass replay. The receipts describe bounded synthetic computation. Scientific
or editorial conclusions still require the appropriate domain evidence and
review. The deadline is checked around bounded calls in the same process.
Hard resource isolation for untrusted workloads remains the worker's role.

Use the end-to-end synthetic case after integrating the main CI repair and
the local streaming contract:

```bash
PYTHONPATH=tests:src python -m unittest -v runtime.test_scientific_tools
```
