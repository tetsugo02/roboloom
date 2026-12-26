# Sensors

sensorは，cameraや触覚などの観測を取得するnodeです．recorderが記録の行にそろえ，方策には `observe` で選んだものを渡します．画像はHWC・3 channel RGBで扱います．画像sensorの `fps` はcameraへの要求rateとnodeの配信周期，設定の `dataset_fps` は記録周期です．

| sensor | `type` | 出力 | 状態 |
| --- | --- | --- | --- |
| [RealSense](realsense.md) | `realsense_rgb` | RGB camera画像 | <span class="status status--verified">実機検証済み</span> |
| [DIGIT](digit.md) | `digit` | 触覚RGB画像 | <span class="status status--verified">実機検証済み</span> |
| [音声](audio.md) | `mel_mono`，`pcm_mono` | mel spectrogram，PCM | <span class="status status--dev">開発中</span> |
| [Pikaの手首camera](pika-cameras.md) | `v4l2_rgb`，`realsense_rgb` | 魚眼とD405のRGB画像 | <span class="status status--dev">開発中</span> |
| [Web camera](webcam.md) | `opencv_rgb` | RGB camera画像 | <span class="status status--dev">開発中</span> |
| [ほかのnodeからの計算](#derived) | `module:Class` | 自分のclassが計算した値 | <span class="status status--mock">模擬のみ</span> |
| [自作のsensor](../contribution/own-classes.md#sensor) | `module:Class` | 自分のclassが読んだ値 | <span class="status status--mock">模擬のみ</span> |

## 機体ごとの対応 { #by-robot }

| 機体 | RealSense | DIGIT | 音声 | Pikaの手首camera | Web camera |
| --- | --- | --- | --- | --- | --- |
| [Rakuda2](../robots/rakuda2/sensors.md) | <span class="status status--verified">実機検証済み</span> | <span class="status status--verified">実機検証済み</span> | <span class="status status--dev">開発中</span> | — | <span class="status status--dev">開発中</span> |
| [PiPER＋Pika Gripper](../robots/piper/index.md) | <span class="status status--dev">開発中</span> | — | <span class="status status--dev">開発中</span> | <span class="status status--dev">開発中</span> | <span class="status status--dev">開発中</span> |
| [Pika Senseを手に持つ](../tutorials/pika-handheld.md) | — | — | — | <span class="status status--dev">開発中</span> | — |

音声とWeb cameraは，どの機体の設定にも足せる種類です．方策の種類まで含めた表は [対応表](../get-started/support-matrix.md) にあります．

## 最新frameの配信 <span class="status status--mock">Mock only</span> { #latest-frame }

DIGITとOpenCV経由のUSB cameraは，専用threadでcameraから読み取れる速度で画像を取得します．RGBの形状とdtypeを確認し，最新の有効なframeを１枚保持します．nodeは `fps` のtickで新しいframeがあるときに１枚配信します．同期読み取りに戻すには [`latest_frame: false`](../reference/configuration/sensors.md#latest-frame) を設定します．

`Envelope.t_capture_ns` はSDKからframeを受け取った直後の単調時計の時刻です．物理的な露光時刻とのずれには，SDKから受け取るまでの待ち時間も含まれます．Recorderと方策の `max_age_ms` はこの取得時刻を使います．

| Statusの項目 | 意味 |
| --- | --- |
| `capture_rate_hz` | 直近１秒で取得した有効frame数 |
| `rate_hz` | nodeが実際に配信した頻度 |
| `overwritten_frames` | 配信前に新しいframeで上書きされた累計．正常な間引きでも増える |
| `latest_frame_age_ms` | 最新frameのSDK受信時刻からstatus取得までの経過時間 |

取得threadの例外は次の読み取りでnodeに伝わります．終了時は取得threadがcameraを解放します．SDKの読み取りが戻らず，終了待ちが２秒を超えると `TimeoutError` になります．

## 複数のnodeから計算するsensor <span class="status status--mock">模擬のみ</span> { #derived }

複数のnodeにまたがる値（関節から求めた手先の位置，2台の触覚sensorの差など）は，機器を開かないsensorとして1か所に書きます．dataset，`observe` に挙げた方策，viewerに，同じ値が同じ名前で渡ります．

```mermaid
flowchart LR
  F["follower"] --> G["grip_touch<br/>compute"]
  L["digit_left"] --> G
  R["digit_right"] --> G
  G --> D["recorder"]
  G -. observe .-> P["policy"]
  G --> V["viewer"]
```

`roboloom.sensors.derived.DerivedSensor` の派生classを，たとえば `.roboloom/<robot>/my_sensors.py` に書きます（[自分のclassを探す場所](../contribution/index.md#own-types)）．

```python
import numpy as np

from roboloom.sensors.derived import DerivedSensor


class GripTouch(DerivedSensor):
    """The gripper's position and how much the two touch images differ."""

    def compute(self, inputs):  # the newest message of each input, by node name
        grip = self.sources["follower"].joint_names.index("r_arm_grip")
        position = inputs["follower"].payload["positions"][grip]
        left = inputs["digit_left"].payload["image"].astype(np.float32)
        right = inputs["digit_right"].payload["image"].astype(np.float32)
        return np.array([position, np.abs(left - right).mean()], np.float32)

    def encode(self, sample):  # what the node sends
        return {"value": sample.value}

    def features(self, dataset_fps):  # the columns of the dataset
        return {
            f"observation.{self.name}": {
                "dtype": "float32",
                "shape": (2,),
                "names": ["grip", "touch_difference"],
            }
        }

    def frame(self, msg, dataset_fps):  # one row; msg is None before the first sample
        value = msg.payload["value"] if msg else np.zeros(2, np.float32)
        return {f"observation.{self.name}": value}
```

```yaml
# nodes/grip_touch.yaml
type: my_sensors:GripTouch
fps: 30
inputs: [follower, digit_left, digit_right]
```

```yaml
# config.yaml: a new column needs a dataset of its own
options:
  touch:
    help: record the gripper's position and the touch difference
    requires: [digit]
    set:
      sensors.grip_touch: nodes/grip_touch.yaml
    dataset: touch
```

```yaml
# nodes/recorder.yaml
max_age_ms:
  grip_touch: 250
```

| `compute` で使うもの | 中身 |
| --- | --- |
| `inputs[<name>].payload` | nodeが送った値．followerと関節の入力は `positions`（それぞれの単位．followerには `velocities`，`target`，`mode` もある）．姿勢の入力は `position`，`quaternion`，`gripper`，`tracking`（追跡を失っている間はfalse．姿勢は最後に得たもののままで，取得時刻だけが新しくなるので，`None` を返す）．cameraと触覚は `image`（HWCのuint8 RGB） |
| `self.sources[<name>]` | 設定から作ったnode．`joint_names`，`unit`，followerの `kinematics()` など．`features` の中でも使える |

- `compute` を呼ぶのは，1秒に最大 `fps` 回です．すべての入力が1度は届いていて，どれかが新しくなったときだけ呼びます．`None` を返すとsampleを送りません．例外を出すと，機器の読み取りの失敗と同じくnodeが止まります．
- sampleの取得時刻は，入力の中で**最も古いもの**です．止まった入力から計算した値は，いつ計算したかによらず，`max_age_ms` を過ぎると欠測として記録し，それを観測する方策は指令を止めます．`max_age_ms` は，入力の中で最も長いものに，このsensorの1周期を足した値以上にします．
- nodeのstatusの `age_ms` は，その最も古い入力の経過時間です．`waiting_for` は，まだ何も届いていない入力の名前です．
- `inputs` に書けるのは，操作者の入力，follower，機器を読むsensorです．自分自身，この種類のほかのsensor，使っていないnode（`--sensors` で外したsensorなど）は，読み込みのときに拒否します．
- modelごとの処理（正規化，画像の縮小や切り出し）は，方策の側に書きます（[方策に書く処理](../policy/custom.md#from-recording-to-model)）．
- 模擬の機器を含め，dataflowの中で動きます．`InProcessSession.from_yaml` は，`sensors` でそのsensorの読み取り関数を渡さない限り拒否します．

## Recorderの設定 { #recorder }

どのsensorも，`nodes/recorder.yaml` の `max_age_ms` にnode名をkeyとした項目が必要です．datasetの行に使えるsampleの古さの上限（ms）で，それより古いものは欠測として記録します（`valid` は0．値は直前の有効なsampleを繰り返し，まだ一度も届いていないときだけ0）．inputとfollowerにも必要です．項目が無いと，設定の読み込みが `max_age_ms.<name>: expected positive finite number`（例：`max_age_ms.digit_left: expected positive finite number`）で失敗し，直すfileを示します．

```yaml
max_age_ms:
  leader: 200
  follower: 200
  camera: 200
  digit_left: 200
  digit_right: 200
```

Rakuda2のtemplateには `camera`，`digit_left`，`digit_right` の項目があります．sensorを追加したときやnode名を変えたときは，この項目も追加・変更します．構成にないnodeの項目は無視されるので，templateはどのoptionの項目も持っています（`digit` optionを使わないときの `digit_left` など）．名前を打ち間違えた項目も同じく無視され，読み込みは正しい名前のnodeの項目がないと報告します．

`storage: video` の画像の codec（AV1 か H.264）は，同じ `nodes/recorder.yaml` の `video_codec` で選びます（[Video codec](../reference/configuration/recorder.md#video-codec)）．
