# Status labels

| Detail | Description |
| --- | --- |
| — | These four labels show how far a feature, robot or configuration key has been checked. They appear at the top of a page, next to headings and in table rows. An item without a label has the same status as the feature its page describes. |

## Labels { #labels }

| Label | Meaning |
| --- | --- |
| <span class="status status--verified">Hardware-verified</span> | Run and checked on real hardware |
| <span class="status status--mock">Mock only</span> | Implemented and checked by tests and the mock (`--mock`) dataflow, not on hardware |
| <span class="status status--dev">In development</span> | Partly implemented, or never run on hardware |
| <span class="status status--design">Design only</span> | At the design stage; not to be used as a feature |

## Current status { #current }

| Item | Status |
| --- | --- |
| [Experiment files built on another (`extends`)](configuration/index.md#experiment-extends), an experiment's [`dataset.fps` and recorder settings](configuration/index.md#experiments), and [`--set`](cli.md#set) | <span class="status status--mock">Mock only</span> |
| Local hooks, policy teleop hooks, lifecycle events and `action.filtered` | <span class="status status--mock">Mock only</span> |
| [Episode hooks](../data/episode-hooks.md) (`hooks:` of the configuration), `check_start` and `HookLink` | <span class="status status--mock">Mock only</span> |
| [What each hook did, in the status and the episode's record, and its notes as dataset columns (`hooks[].record`)](../policy/hooks.md#record) | <span class="status status--mock">Mock only</span> |
| [Hooks that tell the operator, hand over to the leader or end the episode (`notify`, `request`, `hooks[].requests`)](../policy/hooks.md#requests), and `Session.stop_request` | <span class="status status--mock">Mock only</span> |
| [`teleop_hold`](../policy/intervention.md#teleop-hold) | <span class="status status--mock">Mock only</span> |
| [`pickup_blend_s`](configuration/controllers.md#joint) | <span class="status status--mock">Mock only</span> |
| [`teleop_sync`](../policy/intervention.md#teleop-sync) | <span class="status status--mock">Mock only</span> |
| Rakuda2 teleoperated collection | <span class="status status--verified">Hardware-verified</span> |
| [Using only some of the Rakuda2 joints](../robots/rakuda2/index.md#joint-subset) (`joints`, `unused`) | <span class="status status--mock">Mock only</span> |
| Gravity compensation | <span class="status status--verified">Hardware-verified</span> |
| Collection with DIGIT | <span class="status status--verified">Hardware-verified</span> |
| [DIGIT row-seam recovery](../sensors/digit.md#row-seam) (`seam_check`, `recover_after`, `warmup_frames`) | <span class="status status--mock">Mock only</span> |
| [DIGIT band-of-pasted-rows drop](../sensors/digit.md#band) (`find_band`, `bands`; QVGA checked on Rakuda2, VGA unverified) | <span class="status status--verified">Hardware-verified</span> |
| [DIGIT V4L2 backend](../sensors/digit.md#backend) (`backend: v4l2`, the default on Linux; QVGA 60 and 30 fps checked on Rakuda2, VGA unverified) | <span class="status status--verified">Hardware-verified</span> |
| [Latest-frame delivery for DIGIT and USB cameras](../sensors/index.md#latest-frame) (`latest_frame`) | <span class="status status--mock">Mock only</span> |
| Policy inference and intervention on Rakuda2 with your own policy (`policy`, `policy_teleop`) | <span class="status status--verified">Hardware-verified</span> |
| LeRobot checkpoints (`roboloom.policy.lerobot:load`), `lerobot-train` | <span class="status status--mock">Mock only</span> (PiPER + Pika) |
| [Per-episode inference step counting and discard on unexpected policy stops](../policy/run.md#rate-and-steps) | <span class="status status--mock">Mock only</span> |
| [Per-node log files with tracebacks, `hook_error` and `log` in the controller status](../policy/custom.md#output) | <span class="status status--mock">Mock only</span> |
| [Times of the observation given to a policy (`timing`)](../policy/custom.md#timing) | <span class="status status--mock">Mock only</span> |
| [Loading another policy between episodes (`load_policy`)](../policy/run.md#load-policy) | <span class="status status--mock">Mock only</span> |
| [Connecting again to a restarted policy server](../policy/remote.md#restart) | <span class="status status--mock">Mock only</span> |
| [Checking a policy and its hooks on a recorded episode (`check-policy`)](../policy/evaluation.md#check-policy) | <span class="status status--mock">Mock only</span> |
| [Policy and checkpoint metadata in evaluation datasets](../policy/run.md#policy-metadata) | <span class="status status--mock">Mock only</span> |
| [Outcomes of runs that ended early](../data/recording.md#aborted-runs) (`meta/roboloom_aborted.jsonl`) | <span class="status status--mock">Mock only</span> |
| [Observation freshness after synchronous inference, and stale chunk diagnostics](configuration/policy.md#inference) | <span class="status status--mock">Mock only</span> |
| RealSense | <span class="status status--verified">Hardware-verified</span> |
| Asynchronous inference, replaying a recording, a policy in another process (`serve-policy`) | <span class="status status--mock">Mock only</span> |
| [Background episode saving](../data/recording.md#background-saving) | <span class="status status--mock">Mock only</span> (mock dataflows and synthetic frames) |
| [Recorder start checks](../data/recording.md#recorder-start-checks) (free space, consecutive failed saves, and columns that could not be saved) | <span class="status status--mock">Mock only</span> |
| [Follower health fault hold and monitoring while latched](configuration/followers.md#health) | <span class="status status--mock">Mock only</span> |
| [Episode save confirmation and Discard during a recording plan](operator-screen.md#record-and-infer) | <span class="status status--mock">Mock only</span> |
| [Command focus after submit and Esc](operator-screen.md#command-input), [Discard confirmation](operator-screen.md#operations), and [first home confirmation](operator-screen.md#move-home) | <span class="status status--mock">Mock only</span> |
| [Latched follower warnings and motion restrictions](operator-screen.md#latched-followers) and [launcher policy selection](operator-screen.md#launcher-screens) | <span class="status status--mock">Mock only</span> |
| [Stopping, saving, and discarding after a node failure](operator-screen.md#node-failure) | <span class="status status--mock">Mock only</span> |
| [Ctrl-C ESTOP and hold on exit](operator-screen.md#exit-confirmation) and [Session.abort()](python-api/session.md) | <span class="status status--mock">Mock only</span> |
| [Reading the newest samples from a script (`Session.latest`) and ending an episode from `on_tick`](python-api/session.md#latest) | <span class="status status--mock">Mock only</span> |
| [Quality warnings before saving](operator-screen.md#operations) | <span class="status status--mock">Mock only</span> |
| [Keys for the verdict, `finish`](operator-screen.md#operations), and the [key map](operator-screen.md#key-map) | <span class="status status--mock">Mock only</span> |
| [Fields that an experiment gives its episodes or has the operator choose](operator-screen.md#field-choices) (`fields`, `field_choices`) | <span class="status status--mock">Mock only</span> |
| [Bell of the operator screen](operator-screen.md#bell) | <span class="status status--mock">Mock only</span> |
| [Live view in Rerun](../reference/configuration/viewer.md) (`viewer` node, `viz` extra) | <span class="status status--mock">Mock only</span> |
| PiPER, Pika (Gripper, Sense, wrist cameras), web camera, audio | <span class="status status--dev">In development</span> |
| Force feedback (`feedback`), estimators (`estimators`) | <span class="status status--mock">Mock only</span> (paused) |
| Bilateral control design, stage 6 onward | <span class="status status--design">Design only</span> (paused) |

| Detail | Description |
| --- | --- |
| — | Implemented features not listed above count as <span class="status status--mock">Mock only</span>. |

## Writing a label { #usage }

| Detail | Description |
| --- | --- |
| — | `<span class="status status--verified">Hardware-verified</span>`<br>`<span class="status status--mock">Mock only</span>`<br>`<span class="status status--dev">In development</span>`<br>`<span class="status status--design">Design only</span>` |
