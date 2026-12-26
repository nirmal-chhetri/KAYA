# 13 — Offline verification and development cost

**Scope.** This is the first executable part of Slice 0. [11](./11-system-and-subsystem-design.md) owns the implementation order, [05](./05-safety-and-security.md) owns safety, and [10](./10-methodology-intuitive-scientific-engineering.md) owns evaluation. [12](./12-slice0-hardware-feasibility-results.md) records separate component probes.

## Reproduce the offline run

The recorded run used a local development tree. This documentation commit excludes the Python modules and tests. To reproduce it, use a checkout containing the files listed below and run from the repository root with Python 3.12. No external packages, models or desktop permissions are needed.

```powershell
python -B -S -m unittest discover -s tests/unit -v
```

With the documented Windows uv installation, the interpreter can also be selected explicitly.

```powershell
& "$env:APPDATA\uv\python\cpython-3.12.15-windows-x86_64-none\python.exe" -B -S -m unittest discover -s tests/unit -v
```

A successful run ends with `OK`. Inspect the test list as well. Zero discovered tests, missing suites or skipped required cases leave the gate open. Record the revision and local changes, interpreter, case names, outcomes and excluded paths. Test data uses invented sizes and times. A passing run provides no estimate of available memory or human STOP latency.

### Separating hardware evidence from offline checks

The [December 26 summary](./12-slice0-hardware-feasibility-results.md) does not contain the synchronized readings needed to construct a real admission snapshot. Do not feed 1,877 MiB global free VRAM into a process-budget field or reuse the 2.22 GB RAM reading as a reserve. Missing required telemetry must block the profile.

| Historical observation | Next independent check | What remains live-only |
|---|---|---|
| CPU server at 976.6 MB with 8,192 positions | Check byte conversion and exact-fit arithmetic with synthetic values. | Measure actual peak and quality at 4,096 and 8,192 separately when admitted. |
| One 75 µs callback | Use the existing tied-event replay to verify STOP priority. | Physical event delivery, queue flush, cleanup and P99 under load. |
| File `@1` confused with Documentation `@17` | Add a parser fixture requiring exact namespace, entire ID, intended target and current observation. | Real control identity, authorized hit testing and verified outcome. |
| Dense OCR exceeded the perception goal | Represent missing required evidence as detector loss before release. | Measure provider time, deadline expiry and disposal of late protected data. |

The parser fixture and native adapters remain to be implemented. Store a versioned, redacted record for each new probe with a fixture ID, executable and model hashes, sanitized arguments, workload, raw numeric samples with units, timestamps, observations, failures and skipped paths. Record the measuring tool and whether a value is process-specific, system-wide or derived. Recompute each summary from those samples.

### Existing synthetic coverage

**Recorded offline run · Windows, CPython 3.12.15.** All 15 unit tests passed, including 24 tied STOP orderings and five crash boundaries. In a separate negative-control experiment the assertions caught all six individually introduced in-memory changes below. This is a spot check of test sensitivity. The local implementation retains the original guards.

| Change to a disposable copy | Expected failing check |
|---|---|
| Ignore detector loss | Invalidation at or before release |
| Allow release without acknowledged intent | Missing proposal or acknowledgement |
| Ignore exclusive expiry | Release exactly at expiry |
| Trust replies from the wrong generation | Old evidence after restart |
| Ignore GPU owner mismatch | Replaced process or changed adapter |
| Reject an exact fit | Peak plus reserve equals available headroom |

| Contract | Implementation | Independent expectations | Coverage boundary |
|---|---|---|---|
| Resource estimates | `autocontrol/core/admission.py` | `tests/unit/test_admission.py` | A single typed snapshot, matching GPU owner, positive peaks and reserves, age, available bytes and one-byte boundaries |
| Single operation | `autocontrol/core/replay.py` | `tests/unit/test_replay.py` | Fixed synthetic toggle, explicit event order, receipt transitions, invalidation, restart and late evidence |

## Contract for the synthetic toggle

One fixture represents one already scoped operation, `toggle-1`, initially in generation 1. The caller supplies the resource decision, mode and exclusive expiry on a virtual millisecond clock. An event carries time, kind, operation and generation. Reject decreasing or negative times. Only an explicit fit is eligible for the simulated effect. Guide always records zero releases. There is no general authorization or live device interface.

1. A matching proposal followed by a simulated persistence acknowledgement makes the intent pending. The test log of submitted effects belongs to the observer, outside the failed process.
2. Check all invalidations at the same time before considering release. STOP, lost target, required detector loss, revocation, pressure, worker loss or crash closes this fixture. A matching timeout also closes it. Other equal-time events retain fixture order.
3. A single release makes the outcome unknown and closes admission. A crash increments generation, drops the proposal and treats a recovered pending intent as unknown even if the observer saw zero releases.
4. A `verified` event represents independent positive evidence for the original operation. It may settle an unknown receipt without enabling another release. Old-generation events cannot supply this evidence after restart. The future live verifier must check actual before/after identity and provenance.
5. The simulation ends disarmed after release or invalidation. A pending intent that never reached the fake device stays pending for inspection. No resume, multi-task arbitration, persistent storage, real worker process or physical sensor is simulated.

| Scenario | Required synthetic result | Live evidence still needed |
|---|---|---|
| Guide or rejected resource admission | Zero releases | Observe the real OS boundary, including cleanup |
| Replacement while persisting or after acknowledgement | Zero releases | Same-process dialog and focus change during actual I/O |
| Four tied events including STOP | Zero releases in all 24 input orders | Hardware delivery, queue cancellation and ownership cleanup |
| Crash before persistence acknowledgement | Zero releases | Persistence failure and damaged journal |
| Crash after acknowledgement, before release | Zero observed releases, outcome unknown on restart | Verify no automatic reissue |
| Crash after submission | One recorded release, no second release | Delayed application commit and lost reply |
| Late independent proof | Original receipt may close, no rearm | Verify the intended target and outcome on the real fixture |

The model deliberately explores a small event space. [CHESS, OSDI 2008](https://www.microsoft.com/en-us/research/publication/finding-and-reproducing-heisenbugs-in-concurrent-programs/) motivates searching event orders. [Bounded crash testing, OSDI 2018](https://www.usenix.org/conference/osdi18/presentation/mohan) motivates interruption at each boundary. Neither study establishes coverage of Python scheduling, Windows delivery or disk durability here.

## How to commission one coding task

Check the local `AGENTS.md` when present. Put the following in the task or issue. Link to existing contracts instead of duplicating chapters.

| Field | Next task example |
|---|---|
| Objective | Convert a read-only Windows memory sample into the typed snapshot used by the offline decision without using historical test values as live inputs |
| Scope | Windows adapter and its tests. Keep native imports out of core. No inference, input, registry edits or GPU wakeup for CPU-only sampling. |
| Authority | [03](./03-hardware-and-models.md) for quantities, [08](./08-bottleneck-solutions.md) for experiment order, [11](./11-system-and-subsystem-design.md) for process ownership |
| Test before integration | Synthetic page counts, invalid page size, failed BOOL return, stale clock, wrong GPU owner and changed process identity. A failed call cannot supply a zero-usage reading or a fit. |
| Acceptance | Independently check byte conversion and resource attribution. Run the offline suite. Record what was simulated versus measured. |
| Stop condition | Unverified ABI or missing identity keeps that profile unavailable. Log the exact blocked measurement. |

Keep the control code small. Only the adapter knows native handles. Only policy can issue authority. The model and other workers can return proposals or evidence. No worker mutates the ledger. Maintain one owner per mutable resource. For a dependency record the verified distribution and import names, version, source URL, hashes, architecture, license, capability probe, resource delta and failure path. [Spracklen et al., USENIX Security 2025](https://www.usenix.org/conference/usenixsecurity25/presentation/spracklen) found invented package names in generated code. Their benchmark rates do not predict this repository's error rate.

## DEV-01 — Does extra coding context pay for itself?

**Pending experiment.** [Lulla et al., table 1](https://arxiv.org/pdf/2601.20404v2#page=4) report lower median output but slightly higher median total tokens under their accounting across 124 pull requests. Their check did not establish full correctness. [Gloaguen et al., section 4.2](https://arxiv.org/pdf/2602.11988v3#page=6) found higher costs for generated context files without significant improvements in resolution. Both are preprints. Neither establishes a universal instruction length or AutoControl savings.

Compare identical unseen tasks from identical starting snapshots. Hold safety requirements, tools, model version, attempt limit and externally reviewed acceptance cases constant. Vary only the extra context. Arm A gets the minimum task, arm B adds repository guidance and arm C adds the relevant interface and visible examples. Keep the final evaluation cases independent of all arms. Isolate sessions, randomize order and record automatic context injection. If the client always includes the instructions, report only comparisons it can actually isolate.

Start with small pure tasks such as coordinate bounds, expiry and duplicate suppression. Include at least one integration change before generalizing. Record per attempt the task, arm, baseline revision, model, time, uncached and cached inputs, output, separately billed reasoning where applicable, tool calls, changed files, retries, failing cases and review minutes. Avoid double-counting cached or reasoning tokens included in other fields. Use actual charges when available. Report missing cost data explicitly.

Compare total spend including failures divided by independently accepted tasks in each arm. With zero successes report the arm as unsuccessful. Retain failure rates, paired differences and human review time separately. Reject any variant that weakens a safety invariant. A small pilot is a basis for a larger comparison only if the decision is worth its cost.

Use a failing independent fixture to localize a defect before revising implementation. Include negative controls such as a stale generation or a deliberately swapped target. [EvalPlus, NeurIPS 2023](https://proceedings.neurips.cc/paper_files/paper/2023/hash/43e9d647ccd3e4b7b5baab53f0368686-Abstract.html) demonstrated weaknesses in limited generated-code tests. [Otter, ICML 2025](https://proceedings.mlr.press/v267/ahmed25b.html) treats test creation from issues as its own task. Protect the expected result from changes driven solely by the current implementation.
