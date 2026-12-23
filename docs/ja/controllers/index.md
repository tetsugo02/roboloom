# Controllers

controllerは，入力（leader，手に持つ機器，方策）の値をfollowerの目標に変えるnodeです．設定は3つに分かれます．

| 設定 | 役割 | 例 |
| --- | --- | --- |
| `inputs` | 操作する機器を読む | Rakuda-mini（`rakuda_mini`），Pika Sense（`pika_sense`） |
| `controllers` | 入力をfollowerの目標に変える．開始の条件（姿勢合わせ），速度の制限，入力の期限を持つ | `joint`，`pose_ik`，`policy`，`parts` |
| `control` | 機器のmotorに当てる制御則（leaderのばね，重力補償など）．followerやleaderのnode自身が動かす | `spring`，`gravity_comp`，`position` |

```mermaid
flowchart LR
  I["入力<br/>inputs"] --> C["controller<br/>controllers"]
  P["方策"] --> C
  C -- "目標" --> F["follower<br/>followers"]
  F -- "状態" --> C
  L["制御則<br/>control"] -.-> I
  L -.-> F
```

## 種類 { #types }

| Controller | `type` | 入力 | 状態 |
| --- | --- | --- | --- |
| [Leader](leader.md) | `joint` | 同じ関節を持つleader | <span class="status status--verified">実機検証済み</span> |
| [方策](policy.md) | `policy` | 学習した方策（介入には `joint` のleaderも） | <span class="status status--verified">実機検証済み</span> |
| [Pika SenseとIK](pose-ik.md) | `pose_ik`（腕ごとに分けるときは `parts`） | 手に持つ機器の姿勢 | <span class="status status--dev">開発中</span> |
| [自分のclass](../contribution/index.md#own-controllers) | `module:Class` | 操作者の入力か，入力なし（timer，`rate_hz`）．sensorも読める | <span class="status status--mock">模擬のみ</span> |

## episodeの外でのteleop { #teleop }

<span class="status status--mock">Mock only</span>

| 項目 | 動作 |
| --- | --- |
| 利用条件 | controllerが1つ以上あり，すべてのcontrollerが操作者の入力に従う構成で使えます．`joint`，`pose_ik`，内部のcontrollerがすべて操作者の入力に従う `parts`，同じ条件を満たす自作controllerが対象です．方策に `teleop:` がある場合は [teleopと介入](../policy/intervention.md#teleop) を使います． |
| 準備状態 | `teleop` は `start` と同じように，controllerの準備状態と姿勢合わせを確認します． |
| `t` / `TELEOP: OFF ⇄ ON` | 記録せずに入力へ追従する状態と保持を切り替える．停止した episode は切り替えの前に保存か破棄を済ませる |
| `teleop` | 記録せずに follower を入力に追従させる |
| `stop_teleop` | followerを保持します．episodeの外では，teleop中でなくても受け付けます．episode中は `stop` を使います． |
| `start` | 現在の姿勢から記録を始めます．followerは引き続き入力に従います． |
| `home [NAME]` | 初期姿勢へ動かす前に teleop をオフへ切り替えるか，`stop_teleop` を送る |

## 機体ごとの対応 { #by-robot }

| 機体 | Leader | 方策 | 方策＋介入 | Pika SenseとIK |
| --- | --- | --- | --- | --- |
| [Rakuda2](../robots/rakuda2/controllers.md) | <span class="status status--verified">実機検証済み</span> | <span class="status status--verified">実機検証済み</span> | <span class="status status--verified">実機検証済み</span> | <span class="status status--dev">開発中</span> |
| [PiPER＋Pika Gripper](../robots/piper/controllers.md) | — | <span class="status status--dev">開発中</span> | — | <span class="status status--dev">開発中</span> |

sensorと方策の種類まで含めた表は [対応表](../get-started/support-matrix.md) にあります．controllerのkeyの一覧は [Controllersの設定](../reference/configuration/controllers.md) にあります．
