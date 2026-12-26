# Policy

| Module | 説明 |
| --- | --- |
| `roboloom.policy` | `roboloom.policy` は，方策nodeが動かす方策の形と，方策を読み込む関数です．使い方は [方策と推論](../../policy/index.md) の章（特に [自作方策](../../policy/custom.md)）にあり，このページは docstring から生成した説明（英語）を載せます． |

## The policy contract { #contract }

| 任意のmethod | 記録内容 |
| --- | --- |
| `describe() -> dict` | `bind` を含む初期化後に1回呼ばれる．結果は [episodeのmetadata](../../policy/run.md#policy-metadata) に残る．<span class="status status--mock">Mock only</span> |

::: roboloom.policy
    options:
      heading_level: 3
      show_root_heading: false
      members: false

::: roboloom.policy.Policy
    options:
      heading_level: 3

::: roboloom.policy.PolicySpec
    options:
      heading_level: 3

::: roboloom.policy.load_policy
    options:
      heading_level: 3

## Leader sync { #leader-sync }

<span class="status status--mock">Mock only</span>

::: roboloom.inputs.base.SyncPlan
    options:
      heading_level: 3

::: roboloom.inputs.base.TakeoverSyncInput
    options:
      heading_level: 3

## A policy that holds { #hold }

::: roboloom.policy.hold
    options:
      heading_level: 3

::: roboloom.policy.Hold
    options:
      heading_level: 3

## LeRobot { #lerobot }

::: roboloom.policy.lerobot
    options:
      heading_level: 3
      members:
        - load
        - LeRobotPolicy

## Another process { #remote }

<span class="status status--mock">模擬のみ</span>

::: roboloom.policy.remote
    options:
      heading_level: 3
      members:
        - connect
        - serve
        - RemotePolicy
        - RemotePolicyError

## Replay { #replay }

<span class="status status--mock">模擬のみ</span>

::: roboloom.policy.replay
    options:
      heading_level: 3
      members:
        - load
        - Replay

## 記録したepisodeで確かめる { #offline }

<span class="status status--mock">模擬のみ</span>

::: roboloom.policy.offline
    options:
      heading_level: 3
      members:
        - check_policy
        - PolicyCheck

## Hooks { #hooks }

<span class="status status--mock">Mock only</span>

::: roboloom.hooks.Requirements
    options:
      heading_level: 3

::: roboloom.hooks.HookSpec
    options:
      heading_level: 3

::: roboloom.hooks.Hook
    options:
      heading_level: 3

::: roboloom.hooks.HookLink
    options:
      heading_level: 3
      members:
        - notify
        - request
        - record

::: roboloom.hooks.StepContext
    options:
      heading_level: 3

::: roboloom.hooks.ChunkPosition
    options:
      heading_level: 3

::: roboloom.hooks.EpisodeStarted
    options:
      heading_level: 3

::: roboloom.hooks.EpisodeEnded
    options:
      heading_level: 3

::: roboloom.hooks.EpisodeStarting
    options:
      heading_level: 3

::: roboloom.hooks.EpisodeSaved
    options:
      heading_level: 3

::: roboloom.hooks.EpisodeSaveFailed
    options:
      heading_level: 3

::: roboloom.hooks.EpisodeDiscarded
    options:
      heading_level: 3

::: roboloom.hooks.ControlChanged
    options:
      heading_level: 3

::: roboloom.hooks.PolicyRestarted
    options:
      heading_level: 3

::: roboloom.hooks.ObservationStale
    options:
      heading_level: 3

::: roboloom.hooks.HookChain
    options:
      heading_level: 3
