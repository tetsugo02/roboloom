# Hooks in the control loop

<span class="status status--mock">Mock only</span>

A hook of the policy node runs its `step` in the control loop, as the diagram shows. [Episode hooks](#episode-hooks) run outside it, in a process of their own. Which one to use for what is in [Hooks](../policy/hooks.md).

```mermaid
flowchart TD
    Q[queue.popleft: one action period] --> H[hold substitution]
    H --> C[local HookChain in YAML order]
    C --> V[shape + finite + write claims]
    V --> P[pchip lookahead: changed entries use filtered values]
    P --> I[interpolator]
    T[teleop input] --> A[pickup + alignment]
    A --> C2[local HookChain: follower slice, chunk None]
    I --> M[max_speed]
    C2 --> M
    M --> CMD[command: filtered flag]
    CMD --> S[FollowerSafety]
    S --> R[recorder: action.filtered OR per row]
    C -. declared notes .-> R
    C2 -. declared notes .-> R
```

## Placement and safety { #placement }

The node replaces held entries first, so hooks receive complete finite targets. Each hook sees the preceding output; shape, finite values and bit-identical entries outside its effective writes are checked immediately. A hook may change a held joint only when it explicitly claims that joint. Overlapping writes are allowed, logged at load, and later hooks win. Put a shield last.

A policy step runs once per popped action, never on the lookahead action. Changed lookahead entries use the filtered value, avoiding a pchip slope toward a value the hook already rejected. Interpolated ticks retain the period’s per-follower filtered flag. `max_speed`, command deadlines and FollowerSafety still apply.

Teleop steps in the policy node run after pickup/alignment and before the joint controller’s speed limit. Their context names contain only that follower; `chunk` is None. With [`teleop_hold`](../policy/intervention.md#teleop-hold), the held joints get their kept targets back after the hooks. Other joint controllers have the seam disabled. The seam does not replace follower effort signals, one-follower controllers or input-side current laws; future effort feedback remains possible.

## Local execution and observations { #local }

Steps always execute in the local control thread, including when inference is remote. Sending images/actions over a server connection each action period would couple control latency to network and inference latency. Remote protocol 2 negotiates event capabilities; offered server step hooks refuse connection with instructions to use a local factory or `backend: process`. An older server contributes no events.

At bind, each declared observation key is mapped to the source features or joined parts that produce it. Reading an observation invokes a lazy period builder at most once; each source value is cached. A full observation already built for inference/history is reused. Undeclared keys raise KeyError mentioning `observe`; undeclared images are never decoded for hooks. Arrays are read-only snapshots. Read-only hooks declare no writes; YAML limits may narrow sources and must contain every declared write.

## Threading and barriers { #threading }

Each event-capable hook owns one worker and ordered queue. Its step, event and close methods never run concurrently. EpisodeStarted, ControlChanged and PolicyRestarted are barriers only for hooks with step: start waits up to 60 s; the other barriers wait up to `budget_ms * 10`, by default 5000 / rate_hz ms (500 ms at 10 Hz). Event-only hooks never delay control. A start that waits longer, for example behind an earlier EpisodeEnded, is refused whatever on_error says. The timeout of another barrier follows on_error.

All hooks with a step are waited for at the same time, each for up to 10 times its own `budget_ms`. The waits do not add up: the longest of them bounds the wait for an event.

| Change of control | Events | Longest wait at 10 Hz, with the default budget |
| --- | --- | --- |
| Takeover | ControlChanged | 500 ms |
| Handback | ControlChanged, then PolicyRestarted | 1000 ms |
| Recovery from stale observations | PolicyRestarted | 500 ms |

Meanwhile the followers hold, and the policy node neither takes commands nor reports a new status. A `policy` sent right after a `teleop` can therefore be refused with `the policy is already driving`. Keep the handlers of these two events short, and hand slow work to a thread of your own.

While a handback waits, the screen still shows the leader as the driver. `t` then asks for the policy once more and does not start a takeover: press it again when the driver has changed. ESTOP works at any time.

EpisodeEnded is queued without blocking control. Its worker first waits for the episode’s orphaned inferences (SETTLE_S, 10 s cap). The next start barrier queues behind that end event. At shutdown a running episode gets reason shutdown; workers drain for at most 60 s and then close. A worker still draining closes its hook when it finishes; close never races a handler. Event handler exceptions are logged with their traceback and counted in `hook_errors` of the episode the event belongs to; they never go through on_error and do not fail the episode.

A policy’s contributed hook can still share state with async `infer`, which is a different object method outside the hook worker lock. Protect that shared state with your own lock. Keep steps short: the default measured budget is `500 / rate_hz` ms, half an action period (teleop: half the measured input period); exceeding it increments counters and warns, without interrupting Python.

## Recorded notes { #record }

<span class="status status--mock">Mock only</span>

The columns of [`record`](../policy/hooks.md#record) depend on the YAML alone, like `action.filtered`: the recorder never imports a hook. The policy node sends the declared notes on an output of its own, after the commands, together with the sequence numbers of the commands made from that step. The recorder looks up the command each row records, so a row has the notes of its own command, also between two actions (interpolation) and when a command was dropped. Notes that do not reach the recorder in time leave `valid` at 0; they are never taken from another step. Commands and followers do not change.

## Requests { #requests }

<span class="status status--mock">Mock only</span>

```mermaid
sequenceDiagram
    participant H as Hook
    participant S as Session node
    participant P as Policy node
    participant O as Operator screen or Session
    H->>S: teleop / stop, with the time it asked
    Note over S: read the operator's commands first
    alt ESTOP sent, episode over, or a newer command
        S-->>O: refused, with the reason
    else teleop
        S->>P: teleop, as from the operator
        S-->>O: who took over, and why
    else stop
        S-->>O: who asks, and why
        O->>S: stop, then save or discard
    end
```

A [request](../policy/hooks.md#requests) never changes the controller from inside the hook. It is a message that the node's loop sends after the commands of the period. The session node decides, because it alone sees every command of the operator in order. It reads them again after it has taken a request, so that a command given first also counts first; a tie goes to the operator. The policy node drops a hook's takeover that arrives after the episode has failed.

A stop goes to the process that runs the episode. That process counts the time, saves and labels; if the session node stopped the recorder itself, it would go on waiting for an episode that is already over. Only an episode started from another terminal (`roboloom session start`) has no such process, and the session node stops it.

Every policy node has the output for these messages, because the hooks a policy brings are known only once it is loaded. Without a message from a hook, nothing is sent on it.

## Episode hooks { #episode-hooks }

<span class="status status--mock">Mock only</span>

```mermaid
flowchart LR
    CLI[operator screen or Session] -- commands --> SES[session node]
    SES -- control --> R[robot, policy, recorder]
    R -- reports, status --> SES
    SES -- "events, start?" --> H[hooks node: one thread per hook]
    H -- "answer, record, notify, request" --> SES
```

The hooks of the [configuration](../data/episode-hooks.md) are not in the control loop. The session node knows every command and what the recorder answered, whatever controller drives, so it makes the events; a policy node knows neither the result of a save nor anything about collection. User code does not run in the session node itself, because that node forwards ESTOP.

A start that waits for `check_start` is held in the session node, which goes on taking commands. It is dropped by any newer command except `save`, when the operator's process is gone, and when the hooks node does not answer; after the answer the session checks again that every node is ready. The hooks node outlives `quit`, because the last episodes are saved after it. Values recorded too late for the save are appended by the session node on a thread, once the recorder has reported the episode as saved.

## Lifecycle and failure { #lifecycle }

With [`teleop_sync`](../policy/intervention.md#teleop-sync), takeover emits `ControlChanged(takeover)` when sync begins. Teleop step hooks resume at pickup. <span class="status status--mock">Mock only</span>

Only running episodes invoke steps. Takeover emits ControlChanged(takeover), then only hooks whose effective sources include teleop run. Handback emits ControlChanged(handback), then PolicyRestarted(handback). A stale observation pops no action and sends ObservationStale once; recovery resets policy inference and emits PolicyRestarted(stale_recovered). FAULT/ESTOP ticks send no commands or steps. Stop/discard/estop/release/failure/interruption/shutdown deliver EpisodeEnded once, with task, index, dataset root, times, step/command/intervention counts and filtered_steps.

A writing hook defaults to fail: the episode fails and followers hold. Observe-only hooks default to pass. Explicit hold substitutes only the hook’s writable entries with held targets for that period; pass keeps its input. Errors are counted, and the last text of each hook is in the status (`hook_error`). The replacement decision lives in HookChain’s single error-value function so future failure policies can be added without changing these meanings. V1 has no fallback value or on_overrun setting. Requirements additions must be defaulted; HOOKS_API changes only when an existing meaning changes, and newer requirements are refused at load.
