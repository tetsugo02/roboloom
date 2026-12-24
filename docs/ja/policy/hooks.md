# Hooks

<span class="status status--mock">Mock only</span>

hook は policy node のlocalな extension です．policy を変えずに release gate，residual action の補正，lifecycle event の記録を追加できます．hooks は **mock only** です．以下の例は検証済みの tactile detector ではありません．

収集でも使える episode 単位の event，保存の結果，開始前の点検には，[episodeのhook](../data/episode-hooks.md) を使います．

## 1. Write a local hook { #write }

robot configuration の隣か installed package に保存します．この例は gripper の counts が open 側に増える前提です．hardware validation の前に image mean の条件を task-specific な detector に置き換えます．`step` は変更しない場合に `None` を返せます．

```python
# .roboloom/<robot>/release_gate.py
from collections.abc import Sequence

import numpy as np

from roboloom.errors import ConfigError
from roboloom.hooks import Hook, HookSpec, Requirements, StepContext


class ReleaseGate(Hook):
    def __init__(self, joints: Sequence[str], max_image_mean: float = 80):
        self.joints = tuple(joints)
        self.max_image_mean = max_image_mean

    def requirements(self) -> Requirements:
        return Requirements(
            observe=(
                "observation.state",
                "observation.images.digit_left",
                "observation.images.digit_right",
            ),
            writes=self.joints,
            sources=("policy", "teleop"),
            on_error="hold",
        )

    def bind(self, spec: HookSpec) -> None:
        if any(
            spec.units[spec.names.index(j)] != "dynamixel_count" for j in self.joints
        ):
            raise ConfigError("this example assumes counts increasing toward open")

    def step(self, action: np.ndarray, ctx: StepContext) -> np.ndarray:
        observed_state = ctx.observation["observation.state"]
        left = ctx.observation["observation.images.digit_left"]
        right = ctx.observation["observation.images.digit_right"]
        # Mock demonstration only: replace with your validated tactile detector.
        allow = (
            bool(np.isfinite(observed_state).all())
            and max(float(left.mean()), float(right.mean())) < self.max_image_mean
        )
        for joint in self.joints:
            if joint not in ctx.names:
                continue
            i = ctx.index(joint)
            if not allow and action[i] > ctx.state[i]:
                action[i] = ctx.held[i]
        ctx.note(allow_release=allow)
        return action


def make(joints: Sequence[str], max_image_mean: float = 80) -> ReleaseGate:
    return ReleaseGate(joints, max_image_mean)
```

## 2. Claim writes in YAML { #configure }

robot configuration で両方の DIGIT sensor を有効にし，policy node に hook を追加します．`observe` key は follower または node の `observe:` にある source の feature に限ります．policy だけで使う場合は `sources` を `[policy]` に狭め，`teleop:` を省略できます．

```yaml
# Add to nodes/policy_teleop.yaml (its teleop: controllers stay configured).
observe: [camera, digit_left, digit_right]
hooks:
  - factory: release_gate:make
    kwargs:
      joints: [follower.r_arm_grip, follower.l_arm_grip]
      max_image_mean: 80
    writes: [follower.r_arm_grip, follower.l_arm_grip]
    sources: [policy, teleop]
    on_error: hold
    budget_ms: 3
    name: release_gate
```

## 3. Contribute a hook from a policy { #policy-hooks }

任意の `policy.hooks() -> Sequence[Hook]` は `policy.bind(spec)` の後で呼ばれます．`Hook` instance を返します．書き込む hook には以下の YAML claim が必須です．省略すると load を拒否し，追加する entry の 2 行を表示します．policy の hook はこの slot に入ります．slot がない observe-only の hook は先頭に入ります．

```yaml
hooks:
  - from: policy
    writes: [follower.r_arm_grip, follower.l_arm_grip]
```

## 4. Record what a hook noted { #record }

<span class="status status--mock">Mock only</span>

`ctx.note(score=0.8)` で，小さな値（数値，真偽，文字列）を 16 個まで残せます．それぞれの最後の値は [status](../reference/operator-screen.md#hooks) に出て，hook ごとの回数と一緒に [episode の記録](../data/recording.md#episode-records) に入ります．このための宣言は要りません．

dataset のすべての行に値を残すには，名前と dtype（`float32` か `int64`）を `record` に書きます．

```yaml
hooks:
  - factory: release_gate:make
    # kwargs, writes and the rest as above
    name: release_gate
    record: {allow_release: int64}
```

| Column | 内容 |
| --- | --- |
| `hook.release_gate.allow_release` | その行が `action` に記録した command を作った step で，hook が note した値 |
| `hook.release_gate.valid` | その step で宣言した値をすべて note したら 1，それ以外は 0．note しなかった値には，その episode の直前の値が入る（最初の値の前は 0） |

- 宣言した値は，異常がないときも含めて step ごとに note します．takeover の間は，`sources` に `teleop` を含む hook だけが step を実行します．
- `float32` には数値と真偽，`int64` には整数と真偽を渡せます．ほかの値（文字列など）を渡すと，その行の `valid` は 0 になり，`hook_errors` に数えます．hook が選んだ action はそのまま送ります．
- `name` が必須です．使える文字は英数字，`_`，`-` です．`record` を持つ hook どうしは別の名前にします．
- `from: policy` では，policy が提供する hook のうち `step` を持つものがちょうど 1 つ必要です．`backend: server` では拒否します．
- これらの column は dataset の構成の一部です．column なしで記録した dataset の続きには記録できないので，保存先を別の dataset にします（[実験file](../reference/configuration/index.md#experiments) か option の `dataset:`）．
- この dataset で学習した policy に，これらの column は入力されません．

## 5. Check the mock run { #verify }

1. `roboloom validate <robot> --with policy --with policy_teleop --mock` で configuration を確かめます．
2. mock の policy episode を起動し，takeover と handback を試します．step は episode 中だけです．通常の joint teleop/record node では無効です．
3. 画面で `hook_ms`，`hook_max_ms`，`hook_errors`，`hook_error`，`hook_over`，`filtered` を，policy node の詳細で `hooks`（hook ごとの回数と note）を確かめます．方策の [log file](custom.md#output) には，episode の終わりに hook ごとの1行（`ms`，`max_ms`，`errors`，`last_error`，`over`，`changed`，`notes`）が入り，error の traceback も残ります．
4. dataset の `action.filtered` を確かめます．float32 `[1]` で，行内の全 command/follower の OR です．YAML に空でない hook `writes` がある場合だけ column が存在します．`record` の column も確かめます．

hook がどの行で行動を変えるかは，記録した episode を [`roboloom check-policy`](evaluation.md#check-policy) で渡すと分かります．robot も dataflow も要りません．

[configuration table](../reference/configuration/policy.md#hooks)，[Python API](../reference/python-api/policy.md#hooks)，[hook の実行位置](../explanation/hooks.md)を参照してください．
