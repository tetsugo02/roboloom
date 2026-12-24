# Hooks

<span class="status status--mock">Mock only</span>

hook は policy node のlocalな extension です．policy の実装を変えずに，release gate を付ける，residual action を補正する，lifecycle event を受け取る，といったことができます．hooks は **mock only** です．以下の例は検証済みの tactile detector ではありません．

hook には2種類あります．どちらも `hooks:` という key に書きますが，書く file が違います．

| したいこと | hook の種類 | 書く場所 |
| --- | --- | --- |
| 方策の指令を行動の周期ごとに確かめる，変える．行ごとに値を残す | `step` を持つ policy node の hook（このページ） | policy controller の YAML の `hooks:` |
| 収集も含めて，どの episode でも，開始・終了・保存・破棄のときに処理をする．開始を断る | [episodeのhook](../data/episode-hooks.md) | `config.yaml` の `hooks:`（node file の path を書く） |

policy node の hook にも [event](../explanation/hooks.md#lifecycle) は届きますが，方策に関するものだけです（方策の episode の開始と終了，takeover と handback，方策のやり直し，古くなった観測）．episode が保存されたかどうかは届きません．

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

## 5. 操作者に知らせる・引き継ぐ・episode を終える { #requests }

<span class="status status--mock">Mock only</span>

```python
# .roboloom/<robot>/slip_alarm.py
import numpy as np

from roboloom.hooks import Hook, Requirements, StepContext


class SlipAlarm(Hook):
    """Mock demonstration: the gripper closed further than the object allows."""

    def __init__(self, joint: str, closed: float):
        self.joint, self.closed = joint, closed

    def requirements(self) -> Requirements:
        return Requirements(requests=("teleop",))

    def step(self, action: np.ndarray, ctx: StepContext) -> None:
        if ctx.state[ctx.index(self.joint)] < self.closed:
            ctx.notify("the gripper is empty", "warn")
            ctx.request("teleop", "the object slipped")
```

```yaml
hooks:
  - factory: slip_alarm:SlipAlarm
    kwargs: {joint: follower.r_arm_grip, closed: 1700}
    name: slip_alarm
    requests: [teleop]    # and / or stop
```

| 呼び出し | 起こること | 許可 |
| --- | --- | --- |
| `ctx.notify(text, level="info")` | 操作者に `<hook>: <text>` を見せる（画面と `--plain`）．[`bell: true`](../reference/operator-screen.md#bell) なら bell も鳴る．`info` は1回，`warn` は2回，`error` は3回 | 要らない |
| `ctx.request("teleop", reason)` | 操作者が `t` を押したときと同じように，leader に切り替わる（[介入](intervention.md#hook-takeover)） | `requests: [teleop]` |
| `ctx.request("stop", reason)` | 時間が来たときと同じように episode が終わる．保存するか，操作者の判断を待つかも，ふだんと同じ | `requests: [stop]` |

- 許可は YAML の `requests` で決まります．`Requirements.requests` に書いた要求を，YAML の entry が許可していなければ，load を拒否します．許可なしに要求した場合は，そのときに断ります．policy が提供する hook には，`requests` を持つ `- from: policy` の entry を書きます．
- 要求には，操作者の command と同じ検査をします．`teleop` には policy YAML の `teleop:` が必要で，follower が FAULT か ESTOP の間は断ります．操作者の操作が優先です．操作者の最後の command より前に出た要求，ESTOP の後の要求，その episode が終わった後の要求は，効きません．
- 答えは画面に出ます．断った場合も含めて，[episode の記録](../data/recording.md#episode-records) の `requests` に残ります．
- どちらも毎 step 呼んでかまいません．要求は，操作の主が変わる（takeover か handback）か，次の episode が始まるまで，1回と数えます．要求し続ける hook は，handback の後にもう一度引き継ぎます．同じ文は5秒後にまた表示し，同じ level の文は5秒に5つまで表示します．
- その step の action は，要求しても送ります．leader に渡るまで gripper を閉じておくには，action も変えます（`writes`）．
- `requests: [teleop]` は [`teleop_sync`](intervention.md#teleop-sync) と一緒には使えず，load を拒否します．だれも操作していないのに，leader の腕が motor で動くからです．`notify` で知らせ，操作者が `t` を押してください．
- `step` の外（event の handler や自分の thread）では，`self.link.notify(...)` と `self.link.request(...)` を使います．`Hook` を継承した class だけで使えます．
- `link` と `connect` は `Hook` の予約名です．roboloom は `bind` の前に `connect(link)` を呼び，これが `self.link` を設定します．自分の `link` を持つ hook（`__init__` で設定したもの，class の属性，property）では，その `link` を残します．この hook には `connect` を呼ばず，log に warning を出します．`ctx.notify` と `ctx.request` は同じように使えます．自分の method には `connect` 以外の名前を付けてください．roboloom が link を渡して呼んでしまうためです．
- [policy server](remote.md#hooks) の hook は session に要求できません．policy node の `hooks:` に書いてください．

## 6. Check the mock run { #verify }

1. `roboloom validate <robot> --with policy_teleop,digit --mock` で configuration を確かめます．`digit` は，この例が使う2つの sensor のために要ります．`policy_teleop` は `policy` も有効にします．
2. 同じ option で mock の policy episode を起動し，takeover と handback を試します．step が動くのは方策の episode 中だけです．方策のない teleop や収集では動かず，ほかの controller の `hooks:` は load 時に拒否します．
3. 画面で `hook_ms`，`hook_max_ms`，`hook_errors`，`hook_error`，`hook_over`，`filtered` を，policy node の詳細で `hooks`（hook ごとの回数と note）を確かめます．保存した episode では，同じ `hooks` が [記録](../data/recording.md#episode-records) の `controllers.<policy>.hooks` に残ります．方策の [log file](custom.md#output)（`<policy>.log`）には，episode の終わりに hook ごとの1行（`ms`，`max_ms`，`errors`，`last_error`，`over`，`changed`，`notes`）が入り，event の handler のものも含めて，error の traceback が残ります．`<policy>` は controller の名前です．
4. dataset の `action.filtered` を確かめます．float32 `[1]` で，行内の全 command/follower の OR です．YAML に空でない hook `writes` がある場合だけ column が存在します．`record` の column も確かめます．

hook がどの行で行動を変えるかは，記録した episode を [`roboloom check-policy`](evaluation.md#check-policy) で渡すと分かります．robot も dataflow も要りません．

[configuration table](../reference/configuration/policy.md#hooks)，[Python API](../reference/python-api/policy.md#hooks)，[hook の実行位置](../explanation/hooks.md)を参照してください．
