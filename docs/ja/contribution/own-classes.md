# 自作のclassに要るもの

<span class="status status--mock">模擬のみ</span>

sensor，入力機器，controllerのclassに書く属性とmethodの一覧です．classを置く場所と指定の仕方は [自分のpackageから足す](index.md#own-types)，followerは [自分のrobotを足す](../tutorials/own-robot.md) にあります．

```mermaid
flowchart LR
  D["機器"] -- "read" --> S["sensor，入力機器<br/>encode"]
  S -- "sample" --> R["recorder<br/>features，frame"]
  S -- "入力機器のsample" --> C["controller<br/>update"]
  C -- "指令" --> F["follower"]
  F -- "状態" --> C
```

## 共通 { #common }

nodeは1つずつ別のprocessで動きます．どのprocessも設定を読み直し，すべてのclassのobjectを作ります．機器を開くのは，そのnodeのprocessだけです．

| 属性・method | 型・戻り値 | 書くこと | 使われるとき | 必須 |
| --- | --- | --- | --- | --- |
| `keys` | `tuple[str, ...]` | YAMLに書けるkeyのすべて．`type` と基底classのkeyも含める（`(*Source.keys, "port")`．入力機器なら `(*InputDevice.keys, "port")`）．`keys` を書かないclassのYAMLは検査しない | 設定の読み込み | いいえ |
| `__init__(name, cfg)` | — | 基底classの `__init__` を呼び，YAMLの値（`cfg`）を確かめる．機器は開かない．controllerの引数は `(name, cfg, source, followers)` | 設定の読み込み．`validate` と全nodeのprocess | 自分のkeyを読むとき |
| `device_ids()` | `tuple[str, ...]` | 占有するportやserial．2つのnodeが同じものを挙げると，読み込みを拒否する．sensorと入力機器だけ | 設定の読み込み | いいえ（既定は `()`） |

## Sensor { #sensor }

基底classは `roboloom.core.source.Source` です．RGB画像なら `roboloom.sensors.vision.base.ImageSensor`（書くのは `open_device` だけ），ほかのnodeからの計算なら [`DerivedSensor`](../sensors/index.md#derived) を継承します．

| 属性・method | 型・戻り値 | 内容と単位 | 呼ばれる頻度 | 必須 |
| --- | --- | --- | --- | --- |
| `kind` | `str` | 送るsampleの種類の名前（`"force"`） | — | はい |
| `open(mock, dataset_fps)` | [Reader](#reader) | 開いた機器．`mock` がTrueなら，機器を開かずに代わりのReaderを返す | nodeの起動時に1回．そのnodeのprocessだけ | はい |
| `encode(sample)` | `dict` | nodeが送る値（payload）．数，文字列，list．`np.ndarray` は最上位の値にだけ置ける | sampleごと | はい |
| `features(dataset_fps)` | `dict[str, dict]` | datasetの列．名前 → `{"dtype", "shape", "names"}`．数1つの `shape` は `(1,)`．単位は `names` に書いておく（`force_N`） | 何度も．`open` を呼ばないprocessでも呼ぶので，YAMLの値だけで決める | はい |
| `frame(msg, dataset_fps)` | `dict[str, np.ndarray]` | 1行の値．`features` と同じ列，dtype，形にする．`msg.payload` は `encode` が返したもの．最初のsampleが届くまで `msg` は `None` | 記録の1行ごと（毎秒 `dataset_fps` 回）．観測する方策とviewerでも呼ぶ | はい |
| `rate_hz(dataset_fps)` | `float` か `None` | 読み取りの頻度（Hz）．既定はYAMLの `fps`．`None` なら最も速いfollowerの `control_hz` | 起動時 | いいえ |

sampleの古さの上限（ms）は，classではなく `nodes/recorder.yaml` の [`max_age_ms.<name>`](../sensors/index.md#recorder) に書きます．入力機器も同じです．

### Reader { #reader }

`open` が返すobjectです．基底classはありません．

| method | 戻り値 | 内容と単位 | 呼ばれる頻度 | 必須 |
| --- | --- | --- | --- | --- |
| `read()` | `Sample(value, capture_ns)` か `None` | `value` は `np.ndarray`．`capture_ns` は取得した時刻（`time.monotonic_ns()`，ns）．新しい値がなければ `None`．例外を出すとnodeが止まる | 毎秒 `fps` 回（入力機器は `poll_hz` 回）．1周期より短く終える | はい |
| `close()` | — | 機器を閉じる | 終わりに1回．例外のあとも呼ぶ | はい |
| `status()` | `dict` | 操作画面に足す項目 | 毎秒4回 | いいえ |

## 入力機器 { #input }

`kind`，`encode`，`features`，`frame` は基底classにあります．`kind` はcontrollerが確かめるので，変えません．

| 基底class | 使えるcontroller | 書くもの |
| --- | --- | --- |
| `roboloom.inputs.base.JointInput` | `joint` とその派生class | 関節名と単位，`safety_traits`，`open_bus` |
| `roboloom.inputs.base.PoseInput` | `pose_ik` | `open`（[Reader](#reader) を返す），`world_frame`（trackerの座標系の名前） |

`JointInput`：

| 属性・method | 型・戻り値 | 内容と単位 | 呼ばれる頻度 | 必須 |
| --- | --- | --- | --- | --- |
| `safety_traits` | `SafetyTraits` | torqueを切ったとき（`torque_off`：`falls`，`stays`，`lets_go`）と，指令が途絶えたとき（`unattended`：`holds`，`torque_off`，`unknown`）の動き | —（ないとimportで `TypeError`） | はい |
| `__init__(name, cfg)` | — | `super().__init__(name, cfg, joint_names, unit)` を呼ぶ．`unit` は `"rad"` などの文字列 | 設定の読み込み | YAMLに `joints` と `unit` を書かないとき |
| `open_bus(mock)` | bus | `read_positions()` と `close()` を持つobject．`mock` がTrueなら `MockBus` | nodeの起動時に1回．模擬の機器では，leaderの位置から始めるfollowerのprocessでも1回 | はい |
| busの `read_positions()` | `list[float]` | 全関節の位置．関節名の順，宣言した単位．時刻は基底classが付ける | 毎秒 `poll_hz` 回．`poll_hz` がなければ，動かすfollowerの `control_hz` | はい |
| busの `close()` | — | 機器を閉じる | 終わりに1回 | はい |

`control:` でmotorを動かすleaderには，Dynamixel系のbusが要ります．上の2つのほかに，`set_torque`，`read_register` と，制御則に応じて `write_goal_positions`，`write_goal_currents` を持つbusです．足りなければnodeは起動時に止まり，error（`cannot run these control laws`）が足りないmethodを挙げます．

`PoseInput` のReaderが返す `Sample.value` は，次の10個の数です（`roboloom.inputs.base.POSE_FIELDS`）．

| 位置 | 値 | 単位 |
| --- | --- | --- |
| 0–2 | `x`，`y`，`z` | m（`world_frame`） |
| 3–6 | `qx`，`qy`，`qz`，`qw` | quaternion |
| 7 | `gripper`．なければNaN | rad |
| 8 | `tracking`：姿勢を追跡できているか | 1か0 |
| 9 | `engaged`：操作者が遠隔操作を有効にしているか（clutch） | 1か0 |

## Controller { #controller }

!!! warning "`Controller` を直接継承すると，位置合わせがない"
    leaderとfollowerが離れていても，`start` の直後から指令が届きます．残るのはfollowerの `limits` だけです（`max_jump` を超える指令は拒否し，それ以下なら `max_speed` で動く）．関節を写すcontrollerは `JointController` を継承します．

| 基底class | 受け継ぐもの |
| --- | --- |
| `roboloom.controllers.joint.JointController` | 最初の指令の前の位置合わせ（`alignment_tolerance`），速度の制限（`max_speed`），入力の期限（`input_timeout_ms`），`status()` の `state`，`reset()` |
| `roboloom.controllers.base.Controller` | 指令を作る `command()` だけ．上の5つは自分で書く．`Controller.keys` に `input` はないので，`keys` に足す |

| 属性・method | 型・戻り値 | 内容と単位 | 呼ばれる頻度 | 必須 |
| --- | --- | --- | --- | --- |
| `update(intent, views, now_ns=None)` | `dict[str, Envelope]` | follower名 → `self.command(name, target, now_ns)`．`target` は全関節の `list[float]` で，followerの単位．動かさないときは `{}` | 入力のsampleごと（毎秒 `poll_hz` 回）．episodeの外でも呼ぶ．状態の届いていないfollower，途絶えたfollower，latchしたfollowerがある間は呼ばない | はい |
| `reset()` | `None` | 位置合わせをやり直すまで，指令を出さない状態に戻す | followerがlatch（FAULT，ESTOP）している間は状態が届くたび．状態が途絶えたときは1回 | はい |
| `status()` | `dict` | 操作画面に出す項目と [`state`](#state) | 毎秒4回 | 入力に従うなら `state` は必須 |
| `max_followers` | `int` か `None` | 1つのcontrollerで動かせるfollowerの数（既定は `None`：制限なし） | — | いいえ |
| `observes()`，`observe(name, msg)` | `list[str]`，— | [ほかの入力やsensorを読む](index.md#own-controllers) | 最新のsampleごと | いいえ |
| `uses_input`，`update_timed(views)` | `bool`，`dict[str, Envelope]` | [入力なしで指令を出す](index.md#own-controllers) | 毎秒 `rate_hz` 回 | いいえ |

`update` の引数：

| 引数 | 内容 |
| --- | --- |
| `intent.payload` | 入力の値．`JointInput` なら `positions`（入力の単位） |
| `intent.t_capture_ns` | 取得した時刻（ns） |
| `views[<follower>].positions` | 測った位置（followerの単位） |
| `views[<follower>].target` | followerが保持している目標．次の目標はここから決める．なければ `None` |
| `views[<follower>].velocities` | 測った速度（単位/s）．測らない機体では `None` |
| `views[<follower>].mode` | `HOLD`，`ACTIVE`，`HOMING` など |

### `status()` の `state` { #state }

| `state` | `start` |
| --- | --- |
| `following`，`ready`，`running` | 始められる．`worst_diff` も返すなら，`tolerance` 以下のときだけ |
| `aligning` | 始められない．`worst_joint`，`worst_diff`，`tolerance` も返すと，どの関節がどれだけ離れているかを表示する |
| 返さない | 始められない（`controller is None; wait until ready`）．待っても変わらない．[入力のないcontroller](index.md#own-controllers) が返さなければ `ready` になる |
| `waiting_input`，`input_stale` | 始められない．入力が届いていないか，`input_timeout_ms`（既定150）を過ぎて途絶えたときに，nodeがこの値に書き換える |

## 動く例 { #examples }

repositoryの `examples/` にあります．どちらも模擬の機器で記録まで動きます．

| directory | 中身 |
| --- | --- |
| `examples/own_sensor/` | 数を1つ読むsensor `ForceSensor`（`my_force.py`） |
| `examples/own_controller/` | 指令にlow-pass filterをかけるcontroller `FilteredJoint`（`my_filter.py`）と，leader，followerのclass（`my_devices.py`） |

### 数を1つ読むsensor { #example-sensor }

```bash
uv run roboloom init lab_force --template examples/own_sensor
uv run roboloom record lab_force --mock --plain --task press --seconds 5
uv run roboloom check-dataset lab_force --mock
```

```python
# examples/own_sensor/my_force.py
import math
import time

import numpy as np

from roboloom.core.checks import identity
from roboloom.core.source import Sample, Source


class MockForce:  # the opened device; a real one has the same two methods
    def read(self):
        now = time.monotonic_ns()
        return Sample(np.array([2.0 + math.sin(now / 1e9)]), now)

    def close(self):
        pass


class ForceSensor(Source):
    kind = "force"
    keys = (*Source.keys, "port")

    def __init__(self, name, cfg):
        super().__init__(name, cfg)
        self.port = identity(cfg.get("port"), f"{name}.port")

    def device_ids(self):
        return (self.port,)

    def open(self, mock, dataset_fps):
        if mock:
            return MockForce()
        raise NotImplementedError(f"{self.name}: connect to {self.port} here")

    def encode(self, sample):
        return {"force": float(sample.value[0])}

    def features(self, dataset_fps):
        return {
            f"observation.{self.name}": {
                "dtype": "float32",
                "shape": (1,),
                "names": ["force_N"],
            }
        }

    def frame(self, msg, dataset_fps):
        force = msg.payload["force"] if msg is not None else 0.0
        return {f"observation.{self.name}": np.array([force], dtype=np.float32)}
```

```yaml
# nodes/force.yaml
type: my_force:ForceSensor
port: SET_FORCE_PORT
fps: 50
```

```yaml
# nodes/recorder.yaml
max_age_ms:
  force: 200
```

自分のrobotに足す手順：

1. `my_force.py` を `config.yaml` の隣に，`force.yaml` を `nodes/` に写します．
2. `config.yaml` の `sensors` に `force: nodes/force.yaml` を，`nodes/recorder.yaml` の `max_age_ms` に `force: 200` を足します．
3. `nodes/force.yaml` の `SET_FORCE_PORT` を実際のportにします．先に `--mock` で試すなら，見本の `mock.yaml` の `SET_FORCE_PORT` の行を，自分のrobotの `mock.yaml` に足します．

列が増えるので，その列のないdatasetには続けて記録できません（`existing dataset schema differs`）．`config.yaml` の `repo_id` と `output` を変えるか，専用の `dataset` を書いた [option](../sensors/index.md#derived) でsensorを足します．

### 指令にfilterをかけるcontroller { #example-controller }

```bash
uv run roboloom init lab_teleop --template examples/own_controller
uv run roboloom record lab_teleop --mock --plain --task wave --seconds 5
uv run roboloom check-dataset lab_teleop --mock
```

```python
# examples/own_controller/my_filter.py
import time
from dataclasses import replace

from roboloom.controllers.joint import JointController
from roboloom.core.checks import positive


class FilteredJoint(JointController):
    keys = (*JointController.keys, "filter_s")

    def __init__(self, name, cfg, source, followers):
        super().__init__(name, cfg, source, followers)
        self.filter_s = positive(cfg.get("filter_s"), f"{name}.filter_s")
        self.filtered: list[float] = []
        self.filtered_ns = 0

    def update(self, intent, views, now_ns=None):
        leader = intent.payload["positions"]
        now = time.monotonic_ns() if now_ns is None else now_ns
        # The base class aligns before the first command, and again after a gap in the
        # samples: give it the leader itself then, and start the filter from there.
        if (
            self.state != "following"
            or self.last_intent_ns is None
            or now - self.last_intent_ns > self.cfg["input_timeout_ms"] * 1e6
        ):
            self.filtered = leader
        else:
            dt = (intent.t_capture_ns - self.filtered_ns) / 1e9
            weight = dt / (self.filter_s + dt)
            self.filtered = [
                old + weight * (new - old)
                for old, new in zip(self.filtered, leader, strict=True)
            ]
        self.filtered_ns = intent.t_capture_ns
        smooth = replace(intent, payload={**intent.payload, "positions": self.filtered})
        return super().update(smooth, views, now)
```

```yaml
# nodes/controller.yaml
type: my_filter:FilteredJoint
filter_s: 0.1
input: leader
followers: [arm]
alignment_tolerance: 0.3
max_speed: 1.5
command_deadline_ms: 100
input_timeout_ms: 150
```

- filterは基底classの**前**にかけます．位置合わせ，速度の制限，`state` は `JointController` のままです．
- 基底classが返した指令にかけると，最高速度が `max_speed` より下がります．指令は毎回followerが保持している目標から作り直すので，filterが1歩ごとの幅を縮めるためです．
- すでに `joint` controllerのあるrobotでは，`my_filter.py` を `config.yaml` の隣に写し，controllerのYAMLの `type` を変えて `filter_s`（s）を足します．

## errorと直す場所 { #errors }

| error | 直す場所 |
| --- | --- |
| `Can't instantiate abstract class ... abstract methods 'encode', 'features', ...` | classに，挙がったmethodを書く |
| `unknown keys type, fps; it reads port` | classの `keys`．YAMLのkeyをすべて書く（`(*Source.keys, "port")`） |
| `<class> does not set` `` `kind` `` | classの `kind` |
| `max_age_ms.<name>: expected positive finite number` | `nodes/recorder.yaml` の `max_age_ms` に `<name>` の行を足す |
| `the episode could not be saved, so it was not recorded: ... is float64 (1,), features() says float32 (1,)` | classの `frame()`．`features()` と同じ列，dtype，形を返す |
| `<controller>: controller is None; wait until ready` | classの `status()`．`state` を返す |
