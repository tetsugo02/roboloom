# Your own policy

roboloomはmodelの形を決めません．方策は `reset()` と `infer(observation)` を持つobjectで，記録と同じ観測を受け取り，関節の絶対目標を返します．LeRobotのcheckpointを使うときは [LeRobotの方策](lerobot.md) を参照してください．

## The policy's shape { #interface }

`reset()` と `infer(observation)` を持つobjectを返す関数を書きます（`roboloom.Policy`）．

```python
# .roboloom/<robot>/my_policy.py, or an installed package
import numpy as np


class MyPolicy:
    def __init__(self, checkpoint: str): ...

    def bind(self, spec):  # optional; called once, right after loading
        if "observation.images.left_wrist" not in spec.observation:
            raise ValueError("add left_wrist to observe")

    def reset(self): ...  # called when an episode starts

    def infer(self, observation) -> np.ndarray:
        state = observation["observation.state"]  # float32 [n]
        image = observation["observation.images.left_wrist"]  # uint8 [h, w, 3], RGB
        task = observation["task"]
        return self.model(state, image, task)  # [n] or [H, n]


def load(checkpoint: str) -> MyPolicy:
    return MyPolicy(checkpoint)
```

`factory` か `--policy` に `my_policy:load` と書きます．moduleは次の順に探します．

| 場所 | 見つかるか |
| --- | --- |
| install済みのpackage，`PYTHONPATH` に書いたdirectory | 見つかる．robotのdirectoryに同じ名前のfileがあっても，こちらを使う |
| robotのdirectory `.roboloom/<robot>/` | 見つかる（例：`.roboloom/<robot>/my_policy.py`） |
| projectの直下，`src/`，`my_pkg/`，commandを実行したdirectory | 見つからない |

moduleが見つからないときと，見つかったmoduleのimportが失敗したときは，errorが違います．hookのfactoryと `type: module:Class` も，探し方とerrorは同じです．

| error | 意味 |
| --- | --- |
| `No module named 'my_policy'. Searched: ...` | 指定したmoduleがない．探した場所と，fileを置く場所がerrorに出る |
| `my_policy was found, but importing it failed: ...` | fileはある．その中でimportしているものがないか，importできない．最後にfileと行番号が出る．moduleを含むpackageの方が失敗したときは，packageの名前が出る |
| `module 'my_policy' has no attribute 'load'` | moduleにその名前の関数がない |

`SyntaxError` や `NameError` など，moduleのcodeが出したほかの例外は，その文がそのまま出ます．

- **観測**：keyは記録したdatasetの特徴量と同じです（`observation.state`，`observation.images.<名前>`，`observation.<入力の名前>` など）．値はnumpyで，画像は `[h, w, 3]` のuint8（RGB）です．`task` も渡されます．特徴量の一覧は [datasetの特徴量](../reference/dataset-features.md#observation) にあります．
- **出力**：関節の目標値を，記録した `action` と同じ並び（followerを設定の順につないだもの）と単位で返します．1手 `[n]` か，まとめた行動 `[H, n]` です．
- robotごとの観測の名前と大きさ，行動の並び・要素数・単位は，各robotのページにあります（[Rakuda2](../robots/rakuda2/index.md)，開発中の [PiPER](../robots/piper/index.md)）．
- **`bind(spec)`（任意）**：読み込みの直後，episodeより前に1回呼ばれます．`spec`（`roboloom.policy.PolicySpec`）の中身は次のとおりです．
  - `observation`：観測の名前ごとの `dtype`，`shape`，`names`
  - `action`：行動の各要素の名前（`left.joint1`，…，`right_gripper.gripper`）
  - `rate_hz`，`dataset_fps`

  学習時と構成が違う場合は例外を出します．controllerは `failed` になり，理由を画面に出します．失敗状態が続くと，`Session.wait_ready` は理由を含む `SessionError` を上げます．
- **`describe() -> dict`（任意）** は，`bind` を含む初期化の後に1回呼ばれます．`{"checkpoint_step": 12000, "training_run": "pick-7"}` のような情報を返すと，保存したepisodeに記録されます．例外やdict以外の戻り値は `describe_error` に記録され，推論は続けられます．<span class="status status--mock">Mock only</span> [記録される方策のmetadata](run.md#policy-metadata)
- **`close()`（任意）**：[別の方策と入れ替わる](run.md#load-policy) ときに，hook を閉じたあとで1回だけ呼びます．読み込みの途中の検査で断ったときも呼びます．方策が開いたものをここで閉じてください．なければ，方策を手放すだけです．dataflow の終了時には呼びません．[`check-policy`](evaluation.md#check-policy) は，終わりに呼びます．<span class="status status--mock">Mock only</span>

Pythonの型と関数は [Python API：方策](../reference/python-api/policy.md) にあります．

## Selecting observations { #observations }

Rakuda2のtemplateは，DIGITなしで関節状態とRealSenseを方策に渡します．`nodes/policy.yaml` の `observe` を，学習時に使った入力に合わせます．followerの関節状態は常に渡されます．

| 方策に渡す観測 | `observe` | 有効にするoption |
| --- | --- | --- |
| 関節状態＋RealSense（既定） | `[camera]` | `policy` |
| 関節状態＋RealSense＋左右DIGIT | `[camera, digit_left, digit_right]` | `digit`，`policy` |
| 関節状態のみ | `[]` | `policy` |

`digit` を有効にするだけでは，方策の入力は変わりません．`observe` に追加したsensorは，`sensors` にも存在する必要があります．`observe` から外しても，`sensors` にあるsensorは開いて記録します．cameraも使わない構成では，`config.yaml` の `sensors` から `camera` を外してください．起動ごとに選ぶ方法は [sensor選択](run.md#sensor-selection) にあります．

DIGITを入力とする学習済み方策を，DIGITなしでそのまま使えるわけではありません．DIGITなしの入力で学習した方策を使います．LeRobotの読み込みは，必要な入力が足りなければ開始前に拒否します．自作の方策では `bind(spec)` で同じ検査を書けます．

既存projectの設定は，package更新では上書きされません．`roboloom init rakuda2 --update` が，足りないfile（`nodes/policy.yaml` など）を足し，`config.yaml` に足りないoptionを一覧にします．以前のtemplateから移行するときは，`config.yaml` の `options.policy` から `requires: [digit]` を削除し，`nodes/policy.yaml` を `observe: [camera]` に変更します．評価の保存先はDIGITなしなら `datasets/rakuda2-eval`，`digit` も有効なら `datasets/rakuda2-digit-eval` です．

## When the policy fails during an episode { #failures }

- `infer` や `reset` が例外を出すと，controllerは指令を止めて `failed` になり，followerは保持します．理由は画面のcontrollerの行に出ます．traceback が入っている方策の log file の path（`log`）も並びます．
- `roboloom infer`，`Session.record`，操作画面の時間指定の実行は，そのepisodeを破棄します（保存しません）．`Session.record` は `EpisodeFailed` を上げます．方策が最初のactionのあとで失敗したときは，結果が評価のために残ります（[途中で終わった回](../data/recording.md#aborted-runs) <span class="status status--mock">模擬のみ</span>）．
- `stop` か `discard` でepisodeを終えると，方策は `ready` に戻ります．再起動は要りません．次の `start` は `policy.reset()` から始めます．理由の表示は次の `start` まで残ります．方策serverが終わっていたら，[serverを起動し直します](remote.md#restart)．
- 読み込めなかった方策（`bind` の例外を含む）は `failed` のままです．直してから起動し直してください．引数だけが間違っていたときは，[別の方策を読み込む](run.md#load-policy) こともできます．importできない `factory` は，起動する前に [`roboloom validate`](../reference/cli.md#validate) で見つかります．
- followerがFAULTかESTOPになったepisodeも，同じく破棄します．

### What the policy prints and logs { #output }

<span class="status status--mock">Mock only</span>

node ごとに，実行の log directory（設定の隣の `logs/<dataset name>-<time>/`）に `<node>.log` を書きます．方策の controller の名前が `policy` なら `policy.log` です．

| file に入るもの | 補足 |
| --- | --- |
| `print` など，`sys.stdout` と `sys.stderr` に書いたもの | 行ごとに時刻が付く |
| `logging` | `INFO` から．もっと細かく残すには，自分の logger の level を変える：`logging.getLogger("my_policy").setLevel(logging.DEBUG)` |
| traceback | `load`，`bind`，`reset`，`infer`，hook の例外．episode が続く場合も残る．hook の step が毎周期同じ失敗をするときは，episode ごとに1回だけ残す |

- 方策の中の `logging.basicConfig()` は効きません．node が，方策を読み込む前に logging を設定しているためです．`force=True` を付けたときと `logging.config.dictConfig()` では，その設定が効きます．file には，方策の読み込みが終わると再び `logging` が入ります．それまでの記録は，その設定の出力先にだけ出ます．logging の設定は読み込みの中で済ませてください．`reset` や `infer` で変えると，file に入らなくなることがあります．
- 行は queue に入れ，別の thread が書きます．disk が遅くても指令は遅れません．queue が一杯になると行を捨て，捨てた数を file に書きます．
- file が 10 MB に達すると `<node>.log.1` に移します．残すのは1つだけです．
- C の library や子 process の出力は入りません．[`backend: server`](remote.md) では，方策の出力は server の terminal に出ます．

## History, joints left alone, and fresh samples { #hold }

最新のframe以外にmodelが要るものは，controllerに頼みます．modelを作り替えるたびに書き直す必要はありません．正規化，画像の縮小，model独自の行動（差分，一部の関節だけ）を関節の目標へ直す処理は，方策の側に書きます．

```yaml
observation_history: 4                       # default 1: only the latest frame
hold: [follower.torso_yaw, follower.head_yaw, follower.head_pitch]  # default []
```

- **`observation_history: N`**：観測を行動1手ごと（`1/rate_hz` ごと）に1回採ります．まとめた行動のうち推論しない手でも採ります．`infer` には `observation["history"]` も渡ります．観測の各配列を `[N, ...]` に重ねたもので，古い順に並び，最後が今のframeです．episodeの始めは，最初のframeで履歴を埋めます．`history["action"]`（float32 `[N, n]`）は，各frameの前に実行した行動です（始めはfollowerが保持していた目標）．値はfollowerへ送った指令で，recorderが `action` に書くものと同じです．方策の出力が `max_speed` を超えて削られたときは，削られたあとの値が入ります．過去の行動を読むmodelに使います．`N = 1` なら観測は今までと同じです．
- **`hold`**：行動のうち方策が動かさない要素（`<follower>.<joint>`）です．方策がそこに何を返しても（NaNでも），followerが保持している目標に置き換えます．一部の関節だけで学習したmodelも，`[n]` か `[H, n]` を返せば済みます．ほかの要素は有限でなければならず，そうでなければepisodeを止めます．記録した `action` にもその entry が入ります．hold の置換の後に明示的な write claim を持つ hook が変更できます（[dataの形式](../data/format.md#by-configuration)）．
- **`options()`（任意）**：方策が自分でこれらを指定できます．YAMLより優先します．modelを差し替えても設定を書き換えずに済みます．

    ```python
    def options(self) -> dict:
        return {
            "observation_history": 4,
            "hold": ["follower.torso_yaw"],
            "action_horizon": 8,
        }
    ```

- 観測の時刻が要るときは，`options()` に `"timing": True` を足します（[下の節](#timing)）．
- `bind(spec)` には `spec.history`，`spec.hold`，`spec.units`（行動の各要素の単位），`spec.inference`（`sync` か `async`）も渡ります．
- **新しい観測だけを使う**．推論を始める前に，観測する入力やsensorごとにsampleの取得時刻からの経過をrecorderの `max_age_ms.<node>` と比較します．期限を過ぎたsampleがあれば，controllerは `stale_observation` を報告し，補間の途中でも指令を止めます．新しいsampleが届いたら `reset()` して再開します．[recorderの設定](../reference/configuration/recorder.md#recorder)
- 同期の `infer()` 中は，方策nodeのsample受信が止まります．そのchunkの行動を送るときは，推論終了後に取得されたsampleが届くまで，sourceごとに推論で受信できなかった時間を経過から引きます．sampleの更新が止まったsourceは，推論終了後，遅くとも `max_age_ms` で期限に達します．推論が遅く，その間も受信と指令を続ける必要があるmodelでは，[非同期の推論](async.md#asynchronous-inference) を使います．<span class="status status--mock">Mock only</span>

### When the observation was captured { #timing }

<span class="status status--mock">Mock only</span>

遅れを補正する方策（行動の chunk から時刻に合う行動を選ぶ，推論の時間だけ先を予測するなど）には，観測を取得した時刻と，その間に進んだ手数が要ります．`options()` で `"timing": True` を返す方策には，`observation["timing"]` が渡ります．YAML の key はありません．ほかの方策に渡る観測は今までと同じです．

```python
def options(self) -> dict:
    return {"timing": True}

def infer(self, observation) -> np.ndarray:
    timing = observation["timing"]
    late_s = timing["sources"]["camera"]["age_ms"] / 1000
    ...
```

| Key | Type | 値 |
| --- | --- | --- |
| `now_ns` | int | この推論を始めた時刻 |
| `step` | int | episode の始めから実行した，方策の行動の数 |
| `dropped` | int | 前の chunk のうち，間に合わずに捨てた行動の数（[非同期の推論](async.md#asynchronous-inference)）．同期の推論と，`reset()` のあとの最初の推論では 0 |
| `sources.<node>.capture_ns` | int | 観測に入っている，その node の sample を取得した時刻．すべての follower と，`observe` に書いた input と sensor が入る |
| `sources.<node>.age_ms` | float | `now_ns - capture_ns`（ミリ秒） |

- `now_ns` と `capture_ns` は，robot を動かしている計算機の monotonic clock の値です．互いに比べるためだけに使います．[方策の server](remote.md) など，別の計算機の `time.monotonic_ns()` とは比べられません．
- `history` に時刻は入りません．hook にも `timing` は渡りません．

## From a recording to your own model { #from-recording-to-model }

roboloomはmodelの形を決めません．方策には，記録と同じ観測，その履歴，実行した行動を渡し，関節の絶対目標を受け取ります．modelごとに変わる処理は方策の側に書きます．

| 処理 | 書く場所 |
| --- | --- |
| modelが動かす関節の選択 | 方策．ほかの関節には何を返してもよく（NaN），その関節を `hold` に挙げる |
| 正規化（学習dataの統計） | 方策．統計はcheckpointと一緒に保存する |
| 画像の縮小や切り出しなどの前処理 | 方策 |
| 複数のnodeから計算し，記録もする値 | [自分のsensor](../sensors/index.md#derived)．`observe` に挙げる <span class="status status--mock">模擬のみ</span> |
| 行動の形（状態からの差分，一部の関節だけ） | 方策が `infer` の中で絶対目標に戻す |
| 観測の履歴，過去の行動 | roboloom（`observation_history`） |
| 記録より低い行動周期 | k行おきに学習し，`rate_hz` を `dataset_fps / k` にする |
| 制御周期への補間，速度の制限，安全の検査 | roboloom |

repositoryの `examples/policies/chunk_mlp.py` は，これらを一通り行う小さなmodelです（関節状態だけを使い，CPUで数秒で学習できます）．記録したdatasetの `observation.state` と `action` の列を読んで学習し，統計・動かす関節・履歴の長さをcheckpointに保存して，`options()` でroboloomに伝えます．

```bash
uv run python examples/policies/chunk_mlp.py train \
    --dataset .roboloom/rakuda2/datasets/rakuda2 --out outputs/chunk_mlp.pt \
    --history 4 --horizon 8 --stride 3 --exclude torso_yaw head_yaw head_pitch
PYTHONPATH=$PWD/examples/policies uv run roboloom infer rakuda2 --seconds 20 \
    --policy chunk_mlp:load --policy-kwargs "{\"checkpoint\": \"$PWD/outputs/chunk_mlp.pt\"}"
```

15 fpsの記録で `--stride 3` なら，方策の周期は5 Hzです．`nodes/policy.yaml` を `rate_hz: 5` にします．学習でdatasetを読むとき，表の列（`observation.state`，`action`，`action.valid`，`episode_index`，`index`）は `LeRobotDataset(...).hf_dataset` にあります．画像は `dataset[i]` で1行ずつ復号します．`action.valid` が0の行の扱いは [欠損の扱い](../data/format.md#missing-data) にあります．

## Hooks { #hooks }

<span class="status status--mock">Mock only</span>

policy は bind の後に `hooks() -> Sequence[Hook]` を提供できます．local action period の処理は `Hook.step(action, ctx)`，終了処理は `on_episode_ended(event)` に実装します．writing hook には `hooks:` YAML の `from: policy` と write limit が必須です．hold は hook の前に置換し，claim した held joint は hook が変更できます．[hooks](hooks.md) の release gate と，async inference と state を共有する前に [threading](../explanation/hooks.md#threading) を参照してください．
