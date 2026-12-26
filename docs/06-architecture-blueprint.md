# 06 — AutoControl System Architecture Blueprint

**Design candidate · December 26, 2026.** Windows first, Android independently gated. [11](./11-system-and-subsystem-design.md) owns the runtime, record layouts and slice order. [05](./05-safety-and-security.md) owns permission boundaries. This chapter connects them.

---

## 1. Core Architectural Principles

1. **Zero Cloud APIs:** Every component—VLM inference, streaming STT, UI tree extraction, safety verification, and session memory—runs locally on user hardware.
2. **Concurrent observation, serialized effects.** A separate watchdog monitors stop input. The orchestrator limits pending work, prioritizes cancellation and admits one complete action per fresh observation. A progress stream can update the HUD without triggering execution.
3. **One local inference service.** The reported Qwen3.5 paths are 4B CUDA vision and 0.8B CPU text. The 2B AC alternative and 4,096-position battery context require their own trials. Use non-streaming System 1 with dynamic grammar. System 2 can replan a verified failure. Unknown outcomes go to reconciliation. Neither system grants authority.
4. **Least necessary observation.** Check scope before any content read. Prefer native semantics when available. Restrict OCR, image fallback and crop refinement to approved sources. No automatic full-monitor fallback.
5. **Independent policy.** Keep grants and receipts outside model context. Share the same validator and verifier across direct requests, model proposals and macros. Cache reuse is an optimization.
6. **Guide first.** Display a verified landmark, wait for the person and observe the result. The Guide process path never receives an actuator. Cursor and selection anchors are contextual hints only. A second independently pointed object requires another scoped anchor.

---

## 2. High-Level System Architecture

The baseline has three Windows processes. Additional worker processes are experimental. The following diagram shows logical transitions inside the orchestrator. The watchdog and local inference service communicate with it through the interfaces in [11](./11-system-and-subsystem-design.md). Each return to observation invalidates the preceding turn.

### Selecting an observation path

The [December 26 measurements](./12-slice0-hardware-feasibility-results.md) put warm visual prefill at 675.2 ms and dense OCR alone above the 175 ms perception goal. Choose the least expensive path that supplies all required evidence.

1. Start with authorized native semantics and independent protection checks. Omit an image when the observation is sufficient.
2. Request a scoped OCR pass or visual proposal only when permitted and needed. Apply the observation deadline to evidence collection. After clearance, give inference a separate request deadline within the step budget. If any required evidence expires, invalidate that turn. Hand off when the evidence cannot be obtained.
3. Recheck the target after inference. A cache hit, an eligible ID and a successful parse cannot establish that the intended control is still present. An unsupported model profile leads to a fresh authorized observation through a supported route or a manual handoff.

### Orchestrator states

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> LISTENING : PTT
    IDLE --> OBSERVING : scoped text request
    LISTENING --> OBSERVING : scoped command
    LISTENING --> IDLE : cancelled
    OBSERVING --> AWAIT_HUMAN : insufficient evidence
    OBSERVING --> FAST_JIT : approved template available
    OBSERVING --> POLICY_CHECK : deterministic candidate
    OBSERVING --> SYS1_INFER : model needed
    FAST_JIT --> POLICY_CHECK : guard holds
    FAST_JIT --> OBSERVING : guard fails before release
    SYS1_INFER --> POLICY_CHECK : complete proposal
    SYS1_INFER --> AWAIT_HUMAN : invalid or ambiguous
    POLICY_CHECK --> GUIDE_WAIT_CLICK : display verified mark
    GUIDE_WAIT_CLICK --> OBSERVING : relevant user action
    POLICY_CHECK --> AWAIT_HUMAN : confirm or clarify
    AWAIT_HUMAN --> POLICY_CHECK : fresh bound decision
    AWAIT_HUMAN --> OBSERVING : changed context
    AWAIT_HUMAN --> IDLE : denied
    POLICY_CHECK --> IDLE : verified completion or refusal
    POLICY_CHECK --> OBSERVING : wait or new evidence
    POLICY_CHECK --> EXECUTING : effect permit outside Guide
    EXECUTING --> OBSERVING : guard failed before release
    EXECUTING --> SETTLE_VERIFY : submitted
    EXECUTING --> RECONCILING : partial or unknown
    SETTLE_VERIFY --> OBSERVING : verified effect
    SETTLE_VERIFY --> SYS2_RECOVER : proved no effect
    SETTLE_VERIFY --> RECONCILING : uncertain outcome
    SYS2_RECOVER --> POLICY_CHECK : new proposal
    SYS2_RECOVER --> AWAIT_HUMAN : recovery exhausted
    RECONCILING --> OBSERVING : independently resolved
    RECONCILING --> AWAIT_HUMAN : manual resolution
    HALTED --> IDLE : explicit restart when clear
    SUSPENDED_GAME --> IDLE : cleared and resumed
```

### Global transitions

Apply these rules from **every state** before the local arrows above, including while waiting for approval or a provider result. They are omitted from the drawing to avoid duplicating edges.

| Priority | Event | Next state and admission rule |
|---|---|---|
| 1 | STOP, peer loss or liveness timeout | HALTED. Revoke permits and outstanding approvals. Retain unresolved receipts. |
| 2 | Game conflict or protected surface | SUSPENDED_GAME for a game, otherwise HALTED. Stop acquisition and input. |
| 3 | Revocation, resource pressure or PTT interrupt | Cancel outstanding work. Revocation disarms. On pressure disarm the affected profile, reconcile pending work and wait for fresh admission. PTT may enter LISTENING only if permitted and clear of higher priorities. Pending effects require reconciliation before action. |
| 4 | Remaining callbacks | Ignore stale generations. Route late evidence only to its original receipt. |

Restart never replays pending work. A decision requiring manual resolution cannot issue an execution permit. Ignore PTT while suspended or halted. Guide advancement needs the expected target and postcondition, not an arbitrary click.

### Failure boundaries and supervision

Separate ownership from deployment. [Windows threads](https://learn.microsoft.com/en-us/windows/win32/procthread/about-processes-and-threads) share an address space. A hung provider and a native crash require different tests. [Microreboot, OSDI 2004](https://www.usenix.org/legacy/event/osdi04/tech/full_papers/candea/candea_html/) motivates replaceable logic with authoritative state stored elsewhere. [Chrome site isolation](https://www.usenix.org/conference/usenixsecurity19/presentation/reis) illustrates a resource trade-off in another system. Measure overhead here.

| Failure | State to preserve | Required behavior |
|---|---|---|
| Coordinator, watchdog, policy or ledger lost | STOP latch and protected unresolved receipts | Disarm all effects. Start a fresh session only after reconciliation and a new handshake. |
| UIA, vision or OCR worker lost | Grants outside the worker, subject to revalidation | Retire native pointers, frame leases and affected observations. Reobserve through another authorized path only if it independently supplies every required check. |
| Inference or speech worker lost | Verified task progress, revocations and pending receipts | Cancel the turn. Discard prompt or audio buffers. Offer text or a verified direct route only after fresh checks. |
| HUD or trusted controls lost | Independent physical STOP and receipt status | Withdraw guidance, cancel approvals and disarm interactive work until controls and capture exclusion are verified again. |
| Optional history or macro store fails | Required recovery journal remains separate | Disable the affected feature. A failed required receipt store blocks effects. |

Here **peer loss** in the global table means a safety peer. Optional worker failure invalidates dependent work. Loss of required evidence always closes that path. A native crash in the shared host still triggers full host-loss handling.

The coordinator supervises each worker from disabled through starting, ready, busy, draining and stopped. Missed deadlines or invalid results quarantine the worker. Before replacement confirm exit or keep it unavailable. Use a fresh worker generation and reject old replies, even within one turn. Define per-profile startup and request deadlines, byte and queue limits, retry budget and cooldown before enabling automatic restarts. Default to no automatic restart. A heartbeat alone cannot validate a result. Never restart an uncertain effect.

## 3. Unified Cross-Platform Action DSL (Shared by Windows & Android)

Accept one complete command per response. The following vocabulary describes possible operations. Emit only the subset supported by the current mode, adapter, observation and grant.

Coordinates use integer 0–1000 in the current content region. Native IDs (`#id`) and OCR boxes (`@id`) expire with the observation. A model may use an OCR box for localization only after content clearance. An effect still needs independent target verification. Compare the full parsed reference, including its namespace. A valid `@17` can still be wrong for a task that requires `@1`. Invalidate both on a new observation.

| Command | Syntax | Example | Description |
| :--- | :--- | :--- | :--- |
| Native target | `click #<id>` | `click #14` | Resolve the same verified target again. Invoke only when semantics match. |
| OCR target | `click @<id> [left\|right\|double]` | `click @4 left` | Vision only. Require fresh independent identity, hit testing and matching semantics. Omit when unsupported. |
| **Click Coords (Fallback)** | `click <x> <y> [left\|right\|double]` | `click 420 185` | Clicks normalized coordinate `(x, y)` (supports optional coarse-to-fine zoom). |
| **Hover (Menus/Tooltips)** | `hover <x> <y>` or `hover #<id>` | `hover #8` | Moves cursor without clicking to reveal hover-only menus/tooltips. |
| **Type / Set Text** | `type <text>` or `set #<id> <text>` | `set #7 quarterly report` | Uses direct `ValuePattern`/`ACTION_SET_TEXT` if `#id` given, else `KEYEVENTF_UNICODE` keystrokes (never pollutes clipboard). |
| **Hotkey / System Key** | `key <combo>` | `key ctrl+s` / `key back` | OS keyboard chord (Windows) or global system key (`back`, `home`, `recents` on Android). |
| Scroll or swipe | `scroll #<id> <steps>` or `swipe <x1> <y1> <x2> <y2>` | `scroll #3 1` | Signed logical steps, positive toward later content. Start with ±1. Swipe only on Android with vision and an approved gesture region. |
| Launch | `open <target>` | `open notepad` | Verified application alias or independently validated authorized URL only. |
| Guide | `mark #<id> <label>` or `mark <x1> <y1> <x2> <y2> <label>` | `mark #14 Export` | Highlight only. A permitted OCR ID is also valid. Reject line breaks and pipe separators in the decoded label. |
| Refinement | `zoom <x> <y>` | `zoom 420 185` | Request one authorized crop. Never convert a crop request into a click. |
| **Scoped File Tool** | `fs <op> <json_args>` | `fs trash {"path":"..."}` | Scoped local `list`/`move`/`copy`/`rename`/`trash`/`write` (`shell=False`, Recycle-Bin + Saga rollback). |
| **Recall Frame** | `recall <step>` | `recall 3` | Decrypts recent frame `<step>` from `EncryptedRamRingBuffer` on demand. |
| **HUD Caption Reply** | `say <short message>` | `say Opening Settings now` | Renders live caption bubble in HUD (avoids speaker→mic echo). |
| **Wait / Settle** | `wait <ms>` | `wait 600` | Explicit settle pause for loading animations. |
| **Finish / Clarify** | `done <summary>` / `ask <question>` | `done Saved the file` | Completes active task or asks user a concise question. |

**Strict file schemas.** All fields are strings. `list` requires `path` and optionally `pattern`. `move`, `copy` and `rename` require `src` and `dst`. `trash` requires `path`. `write` requires `path` and `content`. Reject duplicate or extra fields, unsafe paths, malformed escapes, excess size and any mismatch between verb and grants. Never allow model-supplied shell commands or overwrite flags. File operations are unavailable in Guide and on Android until explicitly supported.

**Validation.** A `set` target must be a currently verified writable control. `type` requires the authorized focused field. Disable `fill`. Restrict keys to supported layouts, exclude reserved chords and require purpose-specific authorization. Bound waits and recall as specified in 11. Reject any trailing or truncated response. Measure actual template tokens on each profile. Keep display label restrictions separate from literal text. Use one complete example per line in prompts.

---

## 4. Platform Operator Abstraction (Shared Core, Swappable OS Drivers)

Use the observation-only `DeviceOperator` protocol from [11](./11-system-and-subsystem-design.md). Gate every observation with a read grant. A separate executor accepts a single-use permit outside Guide. A completed OS call supplies evidence to the verifier. Only a verified postcondition advances the cursor.

| Capability | Windows Driver (`autocontrol/perception/` & `execution/`) | Android Driver (`android/app/.../driver/`) |
| :--- | :--- | :--- |
| Capture | Window-scoped WGC with leases and transform metadata | Authorized window screenshot with cooldown and resource cleanup |
| Tree | UIA MTA, bounded work and independent protection evidence | Accessibility nodes with display and IME checks |
| Actuation | UIA or supported SendInput path after policy | Verified node action or explicitly supported gesture after policy |
| UI and STOP | Passive overlay, trusted controls, independent input watchdog | Non-obscuring controls and tested independent interruption |
| Inference | Owned loopback server with isolated CPU/CUDA directories | Bounded local service, device-specific CPU or Vulkan validation |
| Audio | User-selected PTT first | Permission-scoped PTT and lifecycle teardown |

## 5. First integration scenario

Run independent fixtures. Guide must retire stale marks and inject nothing. A replaced target, STOP or missing required detector before release forbids submission. In an otherwise valid effectful fixture delay confirmation after release, verify the expected change and require exactly one submission. STOP after release prevents any further submission and leaves the original outcome for reconciliation. See [offline fixtures](./13-engineering-and-verification.md) and [11, section 6](./11-system-and-subsystem-design.md).
