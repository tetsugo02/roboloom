# teleopと介入

`teleop:` を書いた方策では，leaderでfollowerを動かせます．episodeの前に開始姿勢を合わせ，`start` で方策に渡し，episodeの途中で人が介入して，また方策に戻せます．keyの一覧は [方策の設定](../reference/configuration/policy.md#teleop) にあります．

## 設定と操作 { #teleop }

```yaml
# nodes/policy_teleop.yaml (Rakuda2 option policy_teleop)
teleop: [controller.yaml]   # the controller the leader drives through (next to this file)
```

| 操作画面（`t` または click） | 利用時 | `session` / `CommandInput` の command |
| --- | --- | --- |
| `TELEOP: OFF ⇄ ON` | episode の外 | `teleop` で記録せずに leader に追従する．`stop_teleop` で follower を保持する |
| `DRIVER: POLICY ⇄ LEADER` | episode 中 | `teleop` で leader に切り替え（介入），`policy` で方策へ戻す |

ボタンは現在の状態を表示します．Start（`start`）で方策の episode を始めます．teleop 中は現在の姿勢から方策が引き継ぎます．

- Pythonでは `Session.teleop()`，`Session.policy()`，`Session.stop_teleop()` を使います（[Session](../reference/python-api/session.md)）．
- 対応する teleop の controller は `type: joint` だけです．`pose_ik`（PiPER＋Pika Sense など）は，読み込み時に「介入に未対応」として断ります．

## 切り替えの動き { #behavior }

- **関節ごとにつかまえる**：leader に切り替えると，followerの関節はすべて今の目標で止まります．leaderの関節が，その関節の値に `alignment_tolerance`（teleop の controller の値）以内まで近づくか，値をまたぐと，その関節から順にleaderに追従します．操作画面の方策の行に，まだつかまえていない関節と残りの差（`pickup`）が出ます．
- teleop の controller で [`pickup_blend_s`](../reference/configuration/controllers.md#joint) を正の値にすると，つかまえた関節は保持値から動き始めます．すぐに leader の動きに追従しながら，つかまえたときの差が設定した時間をかけて消えます．駆動機構のないものも含め，関節の値を送る leader なら使えます．<span class="status status--mock">Mock only</span>
- gripper は，trigger が対応する位置に届くまで目標を保持します．手で trigger をその位置まで握るか，[leader の同期](#teleop-sync)で trigger を自動で動かせます．leader の同期は <span class="status status--mock">Mock only</span> です．
- 方策へ切り替えると，方策の履歴を消し（`policy.reset()`），followerが保持している目標から補間を始め直します．
- **`home` はleaderも一緒に動かします**：方策に `home:` があると（[home](run.md#home)），`home` はfollowerと同時に，teleop の controller のleaderも同じ姿勢へ動かします．leaderの関節を位置制御（`law: position`）のgroupにしておくと，その関節は `home` の姿勢へ動いたあと，そこで固定されます．cameraの向きを決める胴体と頭をこのgroupにすれば，leader で腕だけを動かしても，cameraの角度は変わりません．

  ```yaml
  # nodes/leader.yaml（teleop で使うleader）の control
  - group: camera
    law: position
    joints: [torso_yaw, head_yaw, head_pitch]
  ```

  手順は，`home` → 必要なら teleop をオンにして腕を開始姿勢へ → `start` です．
- follower が ESTOP・FAULT になったときや信号が途絶えたときは，teleop も止まります．操作可能になってから再び leader に切り替えると，その時点から関節ごとにつかまえ直します．

## hookが求める介入 { #hook-takeover }

<span class="status status--mock">Mock only</span>

`requests: [teleop]` を付けた [方策のhook](hooks.md#requests) は，把持の失敗を見つけたときなどに，自分から介入を始められます．`t` を押したときと同じ介入です．関節はleaderが届くまで止まり，指令の `action.intervention` は1になり，`p` で方策に戻せます．画面に，求めたhookの名前と理由が出ます．`bell: true` なら2回鳴ります．followerは，leaderを今の姿勢に合わせるまで止まっています．このようなhookを動かす間は，leaderのそばにいてください．`t` は方策とleaderの切り替えなので，hookが引き継いだ後に押すと，方策に戻ります．押す前に `DRIVER:` の表示を確かめてください．

`teleop_sync` を使う設定では利用できません．切り替えるとleaderの腕が動くので，始められるのは操作者だけです．

## pickup の前に leader を同期する { #teleop-sync }

<span class="status status--mock">Mock only</span>

方策の YAML に `teleop` と一緒に `teleop_sync` を設定します．teleop に切り替えるたびに，follower の保持目標に合わせて leader が動きます．保持目標が未取得なら，follower の計測位置を使います．

```yaml
teleop: [controller.yaml]
teleop_sync:
  max_speed: 400
  settle_tolerance: 100
  timeout_s: 5
  hold_s: 2
  release_s: 0.25
  leader:
    triggers: true
```

| 設定 | 対応する leader |
| --- | --- |
| `max_speed`，`settle_tolerance`，`timeout_s`，`settle_s`，`hold_s`，`release_s` | motor を駆動できる関節入力の leader．対応表にある位置制御の関節や，`homing` を設定した電流制御の関節を動かします．free の関節と `teleop_hold` で保持する関節は対象外です． |
| `leader.kp_mA_per_count`，`leader.max_mA`，`leader.kd_mA_per_count_s` | 駆動できる電流制御の group のみ．gain と上限を組み合わせると，この移動に使う `homing` の spring の設定を上書きします．合計電流は `max_current_mA` で制限します．damping は行き過ぎを抑えます． |
| `leader.triggers` | Rakuda2 の `rakuda_mini` など，戻り spring の関節がある leader．`spring` group や，固定の `target` を持つ `current_position` group が対象です． |
| `control:` のない受動 leader（GELLO 型など） | joint controller の [`pickup_blend_s`](../reference/configuration/controllers.md#joint) を使います．`teleop_sync` には駆動できる leader が必要です． |

既定値と単位は [方策の設定](../reference/configuration/policy.md#teleop) を参照してください．

```mermaid
sequenceDiagram
    actor Operator
    participant Policy
    participant Leader
    Operator->>Policy: t (teleop)
    Policy->>Leader: 保持目標へ同期
    Note over Policy,Leader: syncing（follower の全関節を保持）
    Leader-->>Policy: leader の計測値
    Note over Policy: settle_s 続けて settle_tolerance 以内，さらに hold_s（または timeout）
    opt hold_s > 0
        Policy->>Leader: 同期の保持を解放
    end
    Note over Policy: picking_up（関節ごとに pickup）
    Note over Policy: following（全関節が追従）
```

- **Settle.** 同期対象の全関節が，follower の単位で `settle_tolerance` 以内に `settle_s`（既定 0.3 秒）とどまると settle が完了します．leader の `takeover_sync` の home 状態は，leader の単位で 1 の許容差を使います．
- **Hold.** `hold_s` が正の場合，settle のあとも leader を同期姿勢に保持するので，操作者はしっかり握れます．方策の行に残り時間が出ます．同期対象の関節が許容差を外れると，settle と hold をやり直します．
- **Timeout.** settle 前に `timeout_s` が経つと，新しい sample が届いた時点で pickup を始められます．全対象関節が許容差内にある間は，hold が終わるまで待ちます．その後は関節ごとに通常の pickup を行います．
- **Release.** `hold_s` が正の場合，同じ leader を使う全 joint controller の同期が終わると，方策が leader の保持を解放します．指令が届かない場合，leader は `timeout_s + settle_s + hold_s + 2` 秒で保持を終えます．`hold_s` が 0 のときは leader 自身が home の settle または timeout で動作を終えます．`release_s` を設定すると，電流制御の同期 spring の力を徐々に弱めます．その間の home 状態は `releasing` です．
- **Trigger rest.** `leader.triggers: true` では，対応表にあり `teleop_hold` で保持しない戻り spring の rest を，その関節の電流上限で gripper の保持姿勢へ動かします．これらの関節も settle の判定に入ります．teleop の joint controller ごとに対象の関節が 1 つ以上必要です．同期の release 後も上書きが残り，leader の status に `trigger_rest` として表示されます．次の同期が上書きを置き換えます．
- **Cancel.** `start`，`policy`，`stop_teleop`，`stop`，`discard`，`home`，`estop`，`release`，`quit` は同期をすぐに終え，trigger を設定した rest に戻します．follower が FAULT や ESTOP になったときや，follower の応答が途絶えたときも，方策の teleop を reset して同じように同期を取り消します．このとき leader の torque はオンのままです．

### leader の開発者向け { #leader-developers }

入力に [`TakeoverSyncInput`](../reference/python-api/policy.md#leader-sync) の `takeover_sync_plan(options) -> SyncPlan` を実装し，reader に `on_sync` を実装します．plan は駆動する関節と rest を変更する関節を leader 側の名前で返します．方策は保持した follower の目標値を leader の単位に逆変換して，`sync` message で送ります．rest を変更する場合は `rest` mapping に leader の関節名と値を入れます．`on_sync` は `{release: true}`（spring を `release_s` かけて離す）と `{cancel: true}`（動きをすぐに終えて rest を戻す．torque はオンのまま）も受け取ります．

## 記録のされ方 { #recording }

- pickup 以降の teleop 指令は，一部の関節を保持中の指令も含めて `action.intervention` が 1 になります．自動同期中の保持指令は 0 です．この特徴量は `teleop:` のある構成だけにあります（[有効 flag](../data/format.md#valid)）．leader も入力として記録するので，dataset 名が変わります（Rakuda2 では `-eval-teleop`）．
- episode の外の teleop は記録しません．episodeの最初の1〜2行は，`start` の直前の人の指令が残ることがあり，`action.intervention` が1になります．

## teleop 中に保持する関節 <span class="status status--mock">Mock only</span> { #teleop-hold }

開始姿勢を合わせるときや episode 中に介入するとき，特定の関節をその場に保つには，方策の YAML に次のように書きます．例では arm の wrist だけを保持します．

```yaml
teleop: [controller.yaml]
hold: [arm.wrist]
teleop_hold: true
```

`hold` の名前は `follower.joint` です．方策の `options()` が `hold` を返すと，そちらが優先されます．入力側の名前，並び，単位が違っても，`type: joint` の対応表を通して使えます．全関節の対応が必要です．

teleop に切り替えるたびに follower の目標値（未取得なら現在位置）を保存します．保持する関節は pickup の対象から外れます．介入中の hook は保持値を受け取り，変更しても速度制限の前に保持値が再適用されます．既定の `false` では全関節が pickup 後に入力に従います．
