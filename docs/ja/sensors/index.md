# Sensors

sensorは，cameraや触覚などの観測を取得するnodeです．recorderが記録の行にそろえ，方策には `observe` で選んだものを渡します．画像はHWC・3 channel RGBで扱います．画像sensorの `fps` はcameraへの要求rateとnodeの配信周期，設定の `dataset_fps` は記録周期です．

| sensor | `type` | 出力 | 状態 |
| --- | --- | --- | --- |
| [RealSense](realsense.md) | `realsense_rgb` | RGB camera画像 | <span class="status status--verified">実機検証済み</span> |
| [DIGIT](digit.md) | `digit` | 触覚RGB画像 | <span class="status status--verified">実機検証済み</span> |
| [音声](audio.md) | `mel_mono`，`pcm_mono` | mel spectrogram，PCM | <span class="status status--dev">開発中</span> |
| [Pikaの手首camera](pika-cameras.md) | `v4l2_rgb`，`realsense_rgb` | 魚眼とD405のRGB画像 | <span class="status status--dev">開発中</span> |
| [Web camera](webcam.md) | `opencv_rgb` | RGB camera画像 | <span class="status status--dev">開発中</span> |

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

## Recorderの設定 { #recorder }

どのsensorも，`nodes/recorder.yaml` の `max_age_ms` にnode名をkeyとした項目が必要です．datasetの行に使えるsampleの古さの上限（ms）で，それより古いものは欠測として記録します（`valid` は0．値は直前の有効なsampleを繰り返し，まだ一度も届いていないときだけ0）．inputとfollowerにも必要です．項目が無いと，設定の読み込みが `max_age_ms.<name>: expected positive finite number`（例：`max_age_ms.digit_left: expected positive finite number`）で失敗します．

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
