# 入力（inputs，trackers）

`inputs:` は操作者の入力機器（leader arm，手に持つ機器）です．入力はfollowerへ直接は指令せず，controllerが入力をfollowerの指令に変えます（[controller](controllers.md)）．`trackers:` は，手に持つ機器の姿勢を測る追跡systemです．

## 共通のkey { #common }

| key | 型 | 既定値 | 単位 | 説明 |
| --- | --- | --- | --- | --- |
| `type` | 文字列 | 必須 | — | 機種（`rakuda_mini`，`pika_sense`）か `module:Class` |
| `poll_hz` | 数値 | 動かすfollowerのうち最も速い `control_hz` | Hz | 入力を読む周期（[制御周期](followers.md#control-rate)）．followerのない構成では必須 |

関節の入力は，関節の位置を入力の単位で `observation.<入力名>` に記録します．姿勢の入力は `x`，`y`，`z`，`qx`，`qy`，`qz`，`qw`，`gripper`，`tracking`，`engaged` を記録します（[datasetの列](../dataset-features.md#observation)）．

## rakuda_mini { #rakuda-mini }

Rakuda2のleader arm（Rakuda-mini）です．関節名と単位（`dynamixel_count`）はRakuda2 followerと同じなので，`joint` controllerは同じ名前の関節どうしを対応させます．`control` を書くと，関節groupごとに制御則で動きます（重力補償，triggerのばねなど）．torqueが切れると落ち（`falls`），sessionの終了時に脱力します（`torque_off`）．

| key | 型 | 既定値 | 単位 | 説明 |
| --- | --- | --- | --- | --- |
| `port` | 文字列 | 必須 | — | U2D2のport（`/dev/serial/by-id/...`） |
| `joints` | 関節名のリスト | 17関節すべて | — | 使う関節．robotの並びの順に書く（[関節の一部だけを使う](../../robots/rakuda2/index.md#joint-subset)）．`motor_ids` と `control` はこの関節の分だけになる．ほかの関節にtorqueが入っていれば起動を拒否する．leaderがほかの関節を保持することはない <span class="status status--mock">模擬のみ</span> |
| `motor_ids` | 整数のリスト | 必須 | — | 関節の順のmotor ID．[Rakuda2 follower](followers.md#rakuda2-follower) と同じ決まった並び |
| `registers` | mapping | 必須 | — | 起動時に照合するEEPROMの値．項目は [Rakuda2 follower](followers.md#rakuda2-follower) と同じ |
| `control` | リスト | — | — | 関節groupごとの制御則（[control](control.md)）．書かなければ読むだけ |
| `bus_watchdog_ms` | 整数か `null` | — | ms | DynamixelのBus Watchdog．電流制御の制御則には実機で必須 |
| `mock_motion` | mapping | — | — | 模擬（`--mock`）のleaderに付ける動き（[mock_motion](#mock-motion)）．実機では何もしない <span class="status status--mock">模擬のみ</span> |

### 模擬のleaderの動き（mock_motion） <span class="status status--mock">模擬のみ</span> { #mock-motion }

書かなければ，模擬のleaderは動きません．書くと，関節の読み値が `今の位置 + amplitude × sin(2πt / period_s)` になります．`t` はleaderを開いて最初に読んだときからの秒数で，始まりの差は0です．値は実機の構成でも読み込みのときに検査します．

| key | 型 | 既定値 | 単位 | 説明 |
| --- | --- | --- | --- | --- |
| `amplitude` | 正の数 | 必須 | counts | 片側の振れ幅．2倍しても `alignment_tolerance`（関節ごとの値を含めて最も小さいもの）を下回る値にする：`stop` でfollowerが止まる位置と次の `start` のときのleaderは，最大で振れ幅の2倍離れる |
| `period_s` | 正の数 | 必須 | s | 1往復の時間 |
| `joints` | 関節名のリスト | 制御則が姿勢を保持しない全関節 | — | 動かす関節．`law: position` と，`target` のない `law: current_position` の関節は保持されるので，書くと拒否する |

```yaml
# configs/roboloom/mock_motion.yaml
nodes:
  inputs.leader:
    mock_motion: {amplitude: 60, period_s: 8}
```

`home` のあともleaderは初期姿勢のまわりで動き続けるため，`amplitude` が `home.tolerance` より大きいと，leaderの結果は `short` になることがあります．

電流制御の制御則（`gravity_comp`，`impedance`）の関節では，[逸走の検査](control.md#current-laws)が模擬のleaderでも働きます．最大の速さ `amplitude` × 2π / `period_s` を `max_velocity` より小さくし，振れを `range` の内側に収めます．外れると，leaderのnodeがerrorで止まります．

## pika_sense <span class="status status--dev">開発中</span> { #pika-sense }

手に持つPika Senseです．姿勢はVive trackerを `trackers:` の追跡systemが読み，顎の開きとclutch（`engaged`）はSenseのserialから読みます．`pose_ik` controllerが腕の関節に変えます（[Pika SenseとIK](../../controllers/pose-ik.md)）．

| key | 型 | 既定値 | 単位 | 説明 |
| --- | --- | --- | --- | --- |
| `port` | 文字列 | 必須 | — | Senseのserial port（`/dev/serial/by-path/...`） |
| `tracker` | `{system, serial}` | 必須 | — | `system`：`trackers:` のnode名．`serial`：trackerのserial番号（`LHR-...`） |
| `stale_ms` | 数値 | `100` | ms | これより古い姿勢やserialの値は，見失ったとみなす |

## 追跡system（trackers） <span class="status status--dev">開発中</span> { #trackers }

追跡systemは1つのnodeで，見えている全ての追跡対象の姿勢をserial番号つきで流します．同じsystemを複数の入力が使えます（USBの受信機と，較正した世界座標は1つ）．

| key | 型 | 既定値 | 単位 | 説明 |
| --- | --- | --- | --- | --- |
| `type` | 文字列 | 必須 | — | `libsurvive` か `module:Class` |
| `poll_hz` | 数値 | 読む入力のうち最も速い周期 | Hz | 姿勢を流す周期 |

### libsurvive { #libsurvive }

Lighthouse（Vive）の追跡をlibsurviveで行います．追跡対象はserial番号（`LHR-...`）で区別します．

| key | 型 | 既定値 | 単位 | 説明 |
| --- | --- | --- | --- | --- |
| `args` | 文字列のリスト | `[]` | — | libsurviveに渡す追加の引数（例：`[--lighthouse-gen, "2"]`） |

## 例 { #example }

```yaml
# nodes/right_sense.yaml
type: pika_sense
port: SET_RIGHT_SENSE_PORT
tracker: {system: lighthouse, serial: SET_RIGHT_TRACKER_SERIAL}
stale_ms: 100
```

```yaml
# nodes/lighthouse.yaml（config.yaml の trackers.lighthouse）
type: libsurvive
args: []
```
