# 方策を動かす

方策nodeの設定と，`roboloom infer` で方策を動かす手順です．keyの一覧は [方策の設定](../reference/configuration/policy.md)，commandのoptionは [CLI](../reference/cli.md#infer) にあります．

## 設定 { #configuration }

```yaml
# nodes/policy.yaml
type: policy
followers: [left, right, left_gripper, right_gripper]  # 全followerを設定の順に
factory: demo_policy:wave           # "module:callable"．方策を返す
kwargs: {}                          # factory に渡す引数
observe: [camera, left_wrist, right_wrist]  # 方策が見る入力とsensor．followerの状態は常に見える
rate_hz: 10                         # 行動1手の周期．学習したdatasetの dataset_fps
interpolation_multiplier: auto      # 指令は rate_hz × この値の周期．省略・auto はfollowerの control_hz から計算
action_horizon: 2                   # まとめた行動のうち，次を求めるまでに実行する手数
max_speed: {left: 1.0, right: 1.0, left_gripper: 3.0, right_gripper: 3.0}  # followerごと，単位/s
command_deadline_ms: 300
```

- `factory` のmoduleは，install済みのpackageを先に探し，見つからなければrobotのdirectory（`.roboloom/<robot>/`）を探します．設定の隣に置いた方策のfileは，`PYTHONPATH` なしで読み込めます．同じ名前のmoduleがinstall済みなら，そちらが使われます．projectの直下と `src/` は探しません（[方策を置ける場所](custom.md#interface)）．
- 方策とcheckpoint，有効にするoption，保存先，task，長さは，projectの [実験file](../reference/configuration/index.md#experiments)（`configs/roboloom/<名前>.yaml`）にまとめます．`roboloom infer --experiment <名前>` だけで走り，`nodes/policy.yaml` は書き換えません．
- `roboloom infer` は，`policy` という名前のoptionを自動で有効にします．`--policy` と `--policy-kwargs` で，YAMLを書き換えずに方策を差し替えられます．ほかの引数を残して1つだけ変えるには [`--set`](../reference/cli.md#set) を使います <span class="status status--mock">Mock only</span>（例：`--set controllers.policy.kwargs.checkpoint=$PWD/outputs/b.ckpt`）．
- templateの既定の方策 `roboloom.policy:hold` は，腕をその場に留めます．実機で，推論の経路を初めて確かめるときに使います．
- 方策が見る観測の選び方は [観測を選ぶ](custom.md#observations) にあります．

```bash
uv run roboloom infer piper-mock --seconds 20 \
  --policy roboloom.policy.lerobot:load --policy-kwargs "{\"path\": \"$PWD/outputs/act/pretrained_model\"}"
```

!!! note "pathは絶対pathで"
    dataflow は一時directoryから起動します．`--policy-kwargs` や方策の YAML の `kwargs` に書くcheckpointのpathと，`PYTHONPATH` は絶対pathにします（shellでは `$PWD/...`）．相対pathはprojectからではなく一時directoryから解決され，見つかりません．

## 記録される方策のmetadata <span class="status status--mock">Mock only</span> { #policy-metadata }

- launcherは選択したfactory，指定された `--policy` の値，またはserverのaddressを表示します．`infer --plain` の起動時には，上書きしたkwargsも表示します．
- `meta/roboloom_episodes.jsonl` の `controllers.<controller>.policy` に，factoryと実際に渡したkwargsを記録し，それぞれの取得元を `config` または `override` で示します．remote方策では，serverのaddressと接続設定を記録します．任意の `describe()` から読み込んだmodelの情報を追加できます．この呼び出しに対応するserverでも使えます．
- kwargsの入れ子を含む文字列が既存のfile・directoryを指すと，`files` にJSON Pointerのkey，指定pathと解決済みpath，検索の基準（`absolute`，`cwd`，`robot`），byte単位のサイズ，UTCの更新時刻を残します．相対pathは，方策nodeの作業directory，robot directoryの順で調べます．factoryには指定した引数を渡します．
- directoryでは調べた通常fileのサイズの合計と最新の更新時刻を残します．fileがなければdirectory自体の更新時刻を使います．directory引数ごとに最大10,000項目を調べ，内部のsymlinkはたどりません．記録するpathは最大16件です．値や項目を省略した場合や走査が不完全な場合は `truncated: true` が付きます．fileの内容はその場所に置いたままで，hashは計算しません．
- `meta/roboloom.json` の `sessions[].policy` に，起動時に明示的に上書きしたfactoryやkwargsも残します．[datasetのmetadata](../data/recording.md#metadata) と [episodeごとの記録](../data/recording.md#episode-records) を参照してください．

## 起動し直さずに別の方策を読み込む <span class="status status--mock">Mock only</span> { #load-policy }

checkpoint を比べるときは，episode と episode の間に，動いている dataflow へ次の checkpoint を読み込めます．camera，触覚 sensor，follower の接続はそのままです．

| どこから | 方法 |
| --- | --- |
| 操作画面 | Ctrl-L を押し，`load_policy kwargs.checkpoint=/data/b.ckpt` と入力する |
| 別の terminal | `roboloom session load_policy kwargs.checkpoint=/data/b.ckpt` |
| Python | `s.load_policy({"checkpoint": "/data/b.ckpt"})`（[Session](../reference/python-api/session.md)） |

| 語 | 意味 |
| --- | --- |
| `kwargs.<key>=<value>` | 今の方策を読み込んだときの kwargs に重ねる．書かなかった key は残る．入れ子の mapping は点で区切る（`kwargs.model.horizon=8`）．list は置き換える（`name` か `group` を持つ mapping の list は，同じ名前の項目ごとに重ねる）．値は，JSON として読めれば JSON，`[` か `{` で始まれば YAML，それ以外は文字列（`True` と `False` は真偽値）．空白を含む値は shell と同じように引用符で囲む |
| `factory=<module:callable>` | 別の方策にする．kwargs は空から始まる |
| なし | 同じ方策を同じ kwargs で読み込み直す．checkpoint の file を書き換えたあとなどに使う |

```python
for checkpoint in checkpoints:  # absolute paths
    s.load_policy({"checkpoint": checkpoint})
    s.record("pick up the cup", seconds=30)
```

1. 新しい方策の読み込みと検査（`options()`，`bind`，hook）は，別の thread で行います．その間，controller は `loading` を表示し，`start` と `teleop` を断ります．follower は保持します．
2. 成功すると，今の方策と入れ替えます．hook も作り直します．古い hook が最後の event を処理して閉じると，controller は `ready` になります．
3. 失敗すると，今の方策が残り，そのまま始められます．理由は controller の行に，traceback は方策の log file に出ます（[log](custom.md#output)）．

| 断る場合 | 代わりにすること |
| --- | --- |
| episode の途中と，保存も破棄もしていない間 | 先に保存か破棄をする |
| teleop 中 | 先に `stop_teleop` を送る |
| `backend: server` | 方策を読み込むのは方策の server．別の方策で [server を起動し直す](remote.md#restart) |
| 方策 node が command を受け取らなかったとき．同期の推論の間は届かないことがある | もう一度送る |

- `observe`，`rate_hz`，`hooks:` とその `writes`，dataset は起動時のままです．`options()` が返さなかった設定は，YAML の値に戻ります．別の sensor や別の周期が要る方策では，起動し直してください．
- episode ごとの記録には，その episode で使った方策が入ります（`controllers.<controller>.policy`）．`meta/roboloom.json` の `sessions[].policy` にあるのは，起動時の指定だけです．
- `roboloom label` と `check-dataset` が表示する成功の数は，dataset の全 episode を数えます．方策ごとには分けません．
- 読み込みの間は，両方の model が memory に載ります．GPU に両方が載らないときは読み込みが失敗し，今の方策が残ります．
- 読み込んだ Python の module は残ります．方策の code を書き換えたときは，起動し直してください．
- port のように1つしか使えないものを hook が開く場合，古い hook が使っている間は新しい hook を作れず，読み込みを断ります．
- `infer --plain` は次の episode を自動で始めます．`--confirm` が尋ねるのも，まだ保存していない間です．どちらでも command を送る時間がないので，操作画面か Python を使ってください．
- 起動時に読み込めなかった方策も，同じ方法で入れ替えられます．

## 周期と手数 { #rate-and-steps }

- 方策nodeは，`rate_hz` の周期で行動を1手ずつ取り出します．並んでいる行動がなくなると，`infer` を呼びます．
- `rate_hz` は，学習に使ったdatasetの `dataset_fps` に合わせます．指令を速くするために `rate_hz` を上げると，行動の列を学習時より速く使い切ってしまいます．
- 既定では，`infer` の間は指令を送りません（同期．[非同期の推論](async.md#asynchronous-inference)を参照）．推論が `command_deadline_ms` より長くかかると，followerはHOLDに入り，止まって待ちます．画面のcontrollerの行に，推論の時間（`infer_ms`，`infer_max_ms`）が出ます．
- 1手ごとの間は補間した目標を送ります（[行動の補間](async.md#interpolation)）．
- `roboloom infer` がepisodeを保存するのは，`--task`（または実験fileの `task:`）があるときだけです．ないときは，起動時にそのことを表示し，操作画面の状態bannerに `NOT SAVED`，launcherの空のtask欄の下に注意が出ます．<span class="status status--mock">模擬のみ</span>
- `--steps N --episodes M` では，episodeごとに方策の手数をゼロから数えます．先に制限時間に達すると，そのepisodeで実行した手数を表示します．<span class="status status--mock">Mock only</span>
- followerの状態報告が途切れるなどして方策が途中でepisodeを終了した場合，そのepisodeを破棄し，理由を表示します．方策は次のepisodeで再開できます．[teleopの介入](intervention.md#teleop) 中もepisodeは続き，方策に戻すと手数の計上を再開します．<span class="status status--mock">Mock only</span>

## 初期姿勢から始める（home） { #home }

方策でも，episodeの前に保存した姿勢へfollowerを動かせます．`roboloom capture-pose <名前>` で姿勢を保存し，`nodes/policy.yaml` に `home:` を書きます．

```yaml
home:
  pose: ../poses/follower/ready.yaml  # roboloom capture-pose ready
  max_speed: 200                      # この max_speed 以下（followerの単位/s）
  tolerance: 30                       # 測った各関節がこの差以内なら到着
  timeout_s: 30                       # 任意
```

- followerが複数のときは，`home: {left: {...}, right: {...}}` のようにfollowerごとに書きます．書かなかったfollowerは動きません．
- `roboloom infer --home [NAME]` は episode ごとに初期姿勢への移動を予定します．`NAME` を省くと既定姿勢を使います．launcher では `Move home before every episode` を有効にして姿勢を選びます．TTY では [Move home](../reference/operator-screen.md#move-home) または [plain mode の入力欄](../reference/cli.md#infer) で初回の移動を確定または省略します．Python では `Session.home(pose=...)` または `Session.record(..., home=...)` を使います． <span class="status status--mock">Mock only</span>
- 到着は，送った目標ではなく測った関節で確かめます．移動のあと，すべての関節が `tolerance` 以内に入れば `reached` です．2秒たっても入らなければ `short` として関節名と差を表示し，`home` は失敗，`start` は拒否します．
- 開始前の検査は `home` と同じく，録画中・追従中は `home` を拒否し，移動中は `start` を拒否します．1秒以上報告のない follower があるときも，`home` を拒否します．
- `teleop:` のある構成では，`home` はleaderも一緒に動かします（[teleopと介入](intervention.md#behavior)）．

## Pythonから動かす { #python }

方策は，dataflowの中の方策nodeが `"module:callable"` の参照から読み込んで動かします．Pythonからは，起動する構成と方策を `Session.launch` に渡します（[Session](../reference/python-api/session.md)）．方策の書き方は [自作の方策](custom.md) にあります．

```python
# my_lab/policies.py
class MyPolicy:
    def __init__(self, checkpoint: str): ...
    def reset(self): ...
    def infer(self, observation):
        return self.model(observation)  # [H, n]


def load(checkpoint: str) -> MyPolicy:
    return MyPolicy(checkpoint)
```

```python
from pathlib import Path

from roboloom import Session

with Session.launch(
    "rakuda2",
    options=["policy"],  # 既定は関節状態＋RealSense．DIGITを使うなら "digit" も選ぶ
    policy="my_lab.policies:load",
    policy_kwargs={"checkpoint": str(Path("outputs/act/last").resolve())},
) as s:
    s.wait_ready()  # 方策の読み込みが済むまで
    for k in range(10):
        s.record(f"pick up the cup (eval {k})", seconds=30)  # 評価dataとして保存
```

- 観測するsensor（`observe`），周期（`rate_hz`），まとめた行動のうち何手を実行してから次を求めるか（`action_horizon`）は，`nodes/policy.yaml` で決めます．
- 方策が読み込めず（`bind` の例外を含む），controllerの失敗状態が続くと，`wait_ready` は理由を含む `SessionError` を上げます．

## sensor選択 <span class="status status--mock">模擬のみ</span> { #sensor-selection }

起動・記録するsensorと，方策が観測するsensorは，別々に選べます．`load_config(..., sensors=[...], observe=[...])` と `Session.launch(..., sensors=[...], observe=[...])` で指定します．`None` は設定の既定，`[]` は選択なしです．followerの状態は常に渡します．`RobotConfig` を渡すときは，`load_config` で選択を確定してください．`Session.launch` は，追加の選択の引数を拒否します．

```python
with Session.launch(
    "rakuda2",
    options=["policy"],
    sensors=["camera", "audio"],
    observe=["camera"],
    policy="my_lab.policies:load",
) as session:
    session.wait_ready()
    session.record("pick", seconds=20)
```

- CLIでは `--sensors camera,audio --observe camera`，空の選択は `--sensors "" --observe ""` です．launcherには，起動するsensorと方策の観測のチェック欄が別々にあり，前回の選択を保存します．
- 選ばなかったsensorのYAMLは読み込みません．起動していないsensorを観測に指定するとerrorです．
- 左右のDIGITを含め，optionで追加されるsensorも個別に選べます．選択は，optionを適用したあとに決まります．
- 任意のsensorは `{file: nodes/audio.yaml, default: false}` と宣言します．従来の文字列のpathは，既定で有効です．
- `observe` に含めないsensorも，起動すれば記録します．

設定の書き方は [sensor選択](../reference/configuration/sensors.md#sensor-selection) にあります．[音声](../sensors/audio.md)も参照してください．

## PiPER＋Pikaでの手順（模擬） <span class="status status--dev">開発中</span> { #piper-pika }

1. 模擬のSenseで記録します（[Pika SenseとIKによる遠隔操作](../controllers/pose-ik.md)）．

    ```bash
    uv run roboloom record piper-mock --task "pick" --seconds 15 --episodes 5 --home --plain
    ```

2. 記録したdatasetで，LeRobotの学習（`lerobot-train`）を行います（[LeRobotで学習する](lerobot.md#training)）．学習の前に `labstatus` でGPUの空きを確かめます．
3. 学習したcheckpointで動かします．

    ```bash
    uv run roboloom infer piper-mock --seconds 20 --task "pick" \
      --policy roboloom.policy.lerobot:load \
      --policy-kwargs "{\"path\": \"$PWD/outputs/train/act_piper_mock/checkpoints/last/pretrained_model\"}"
    ```

    `--task` を付けると，実行した回を評価のdataとして保存します．
