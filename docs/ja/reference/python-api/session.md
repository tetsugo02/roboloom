# Session

`roboloom` packageの直下にある，収集と推論のための API です．使い方の例のあとに，docstring から生成した説明（英語）を載せます．

## 構成 { #architecture }

調べたrobot学習の系（franka_ros2，DROID，deoxys，diffusion_policy，OpenPI など）は，どれも次の 3 つを分けていました．

- motorを動かす速いloop
- 遠隔操作と記録
- 方策

roboloom も同じ構成をとります．

- **dora の dataflow**：次のものが，それぞれ別のprocessで動きます．
  - followerのnodeと leader node（制御のloop）
  - sensor
  - recorder
  - 方策node
- **`Session`**：dataflow を起動し，出来事を送ります．出来事とは，開始，停止，保存，task 名などです．制御のloopは回しません．
  - そのため，利用者のscriptが重い処理をしたり，止まったりしても，制御の周期は乱れません．

実験ごとの設定（方策，option，保存先）は，`Session.launch(experiment=...)` で渡せます．名前（`configs/roboloom/<名前>.yaml`），fileのpath，同じkeyのmappingのどれかです（[実験file](../configuration/index.md#experiments)）．

## 設定を読む { #loading-a-configuration }

設定は，fileのpathでも，`.roboloom/` の下の機体名（`rakuda2` は `.roboloom/rakuda2/config.yaml`）でも指定できます．

起動optionは `options=` で選びます．指定したoptionと，それが必要とするoptionが有効になります．`None`（既定）なら `default: true` のoptionが有効です．CLIの `--with`／`--without` と違い，`options=` は有効にするものの全体を表します（既定のoptionに足すのではありません）．`mock=True` はmock device，`mock=False` は実機で動かします．`None` ならYAMLの `mode`（既定 `hardware`）に従います．

```python
from roboloom import load_config

cfg = load_config("rakuda2", options=["gravity", "digit"])
print(cfg.options, cfg.repo_id)  # ('digit', 'gravity') local/rakuda2-digit
```

`load_config(..., video_codec="av1")` と `Session.launch(..., video_codec="av1")` で，`storage: video` の画像を AV1 で記録します（`"h264"` は H.264，`None` は recorder の YAML の指定．どちらもなければ H.264）．構成済みの `RobotConfig` を渡すときは `load_config` で選びます．既存のdatasetと codec が違うときの扱いは [Video codec](../configuration/recorder.md#video-codec) を参照してください．

### 値を変える { #changing-a-value }

値は，読み込むときに渡します．読み込み済みの `RobotConfig` は書き換えません（`dataclasses.replace` で写したものも同じです）．nodeは別のprocessでfileを読み直すので，objectに書いた値のほとんどはnodeに届きません．`Session.launch(cfg)` は，変わった項目（`output`，`controllers.controller.max_speed`）と正しい渡し方を示して `ConfigError` にします．

```python
cfg = load_config(
    "rakuda2",
    mock=True,
    experiment={
        "dataset": {"root": "data/trial", "repo_id": "local/trial"},
        "nodes": {"controllers.controller": {"max_speed": 500}},
    },
)
```

| 変えるもの | 渡し方 |
| --- | --- |
| 保存先（`output`，`repo_id`） | `experiment={"dataset": {"root": ..., "repo_id": ...}}` |
| `dataset_fps` | `experiment={"dataset": {"root": ..., "repo_id": ..., "fps": ...}}` |
| nodeの設定（followerを除く） | `experiment={"nodes": {"<role>.<node>": {...}}}` |
| recorderの設定（`max_age_ms` を除く） | `experiment={"nodes": {"recorder": {...}}}` |
| option，模擬か実機か，sensor，観測，video codec | `options`，`mock`，`sensors`，`observe`，`video_codec` |
| `max_age_ms`，viewer・episodeのhook・followerの設定，ほかのcontrollerの中のcontroller（`teleop:`，`parts:`）の設定 | YAML file |

- `load_config` は，`experiment` のmappingを `Session.launch` と同じく[実験file](../configuration/index.md#experiments)として検査します．未知のkeyは拒否し，相対pathの `dataset.root` はcommandを実行したdirectoryから見ます．mappingの `robot` と `options` は使わないので，最初の引数と `options=` で渡します．
- 比べるのは，`RobotConfig` のfield，各nodeのYAML，組み込みのnode classの属性のうちkeyと同じ名前のものです．nodeがkeyから計算した属性（`deadline_ms` など），方策のcontrollerの属性 `hold`（方策の `options()` が置き換えます），自作のnode classの属性は比べません．自作のclassは，自分で求めた値を属性に持ち，`self.cfg` には書き込みません．読み込んだ後に書き込むと変更とみなされ，同じ `RobotConfig` の次の `launch` が拒否されます．

## episodeを録る { #recording-episodes }

```python
from roboloom import Session

with Session.launch("rakuda2", options=["gravity"]) as s:
    s.wait_ready()
    result = s.record("pick up the cup", seconds=30)
    if result.pending:
        (result,) = s.wait_saves()
    print(result.index, result.frames, result.warnings)
```

- `launch` は，すべてのnodeが状態を報告し始めるまで待ちます．
- 毎回の `start` の前に，followerがleaderから `alignment_tolerance` 以内にあるかを確かめます（最初の位置合わせだけではありません）．`record` はepisodeごとに，揃うまで待ちます（`ready_timeout`，既定 60 秒）．`start` は，ずれていると `SessionError` を出します．
- 既定は実機です．mock deviceで動かすときは `mock=True` を渡します．
- `launch` の `options`・`mock` は，設定をpathか機体名で渡すときに使います．読み込み済みの `RobotConfig` を渡す場合は，`load_config(..., options=..., mock=...)` で選んでおきます．`Session.launch(cfg, mock=True)` は，`experiment`・`sensors`・`observe`・`video_codec` と同じく `ConfigError` になります．
- 各nodeのprocessには，有効なoptionが `ROBOLOOM_OPTIONS`，modeが `ROBOLOOM_MODE` で渡ります．
- 通常は `with` を抜けると `close()` を呼びます．
  - 途中のepisodeがあれば破棄する．
  - `operator` が設定されていれば，腕を支えるように求める．Enter で follower も脱力し，`hold` と入力すると follower は保持を続ける．
  - 保存待ちの処理を待ってからdataflowを止める．
  - leader は脱力する．follower は，脱力を選んだときだけtorqueを切り，それ以外はtorqueと最後の目標を保持する．ただし，放置したときに保持しない（`unattended` が `holds` でない）follower は保持しない．性質は [脱力したときと放置したときの性質](../configuration/followers.md#torque-off-and-unattended) にある．
  - scriptから決めるときは `s.close(release=True)`（脱力）または `s.close(release=False)`（保持）を呼ぶ．
- `KeyboardInterrupt` で `with` を抜けるときは `abort()` を呼び，例外を伝えます．dataflow の起動中に中断された `launch()` も `abort()` を呼びます． <span class="status status--mock">Mock only</span>
- logは，設定fileの隣の `logs/<dataset name>-<time>/` に残ります（例：`logs/rakuda2-digit-20261102-101500/`）．
  - `dora.log`：dora のmessageと，異常終了したnodeの出力
  - `<node>.log`：各nodeの `print` と `logging` の出力と，[traceback](../../policy/custom.md#output)（10 MB で `<node>.log.1` に移す）．何も出力しなかったnodeのfileはない．名前が `dora`，`digit`，`rerun-server` のnodeは `<node>-node.log` に書く． <span class="status status--mock">Mock only</span>
  - leader のtrace
  - 場所は `s.log_dir` で分かります．

| 呼び出し | 開始条件の待機 |
| --- | --- |
| `wait_ready(timeout=30.0, *, on_wait=None)` | episodeを開始できるまで待つ．待機が1秒に達すると，その時点の理由を `on_wait(warning)` に渡す．以降，理由が変わった場合は最新の内容を最大5秒に1回渡す．[連続保存失敗の上限](../../data/recording.md#recorder-start-checks) に達すると直ちに `SessionError` になる．diskの空き容量は待機中に確保できる．<span class="status status--mock">模擬のみ</span> |
| `record(..., ready_timeout=60.0, on_wait=None)` | episodeごとに，開始前の `wait_ready` にtimeoutとcallbackを渡す．<span class="status status--mock">模擬のみ</span> |

| 呼び出し | 中断時の動作 |
| --- | --- |
| `abort()` | dataflow の稼働中は FIFO に直接 ESTOP を送り，記録中または停止済みの episode を破棄する．follower の torque を維持して `quit` を送り，保存待ちの処理が終わるまで待つ．操作者への確認は省く．繰り返し呼び出せる． <span class="status status--mock">Mock only</span> |
| `record(...)` | episode 中の Ctrl-C は先に ESTOP を送り，episode を破棄してから `KeyboardInterrupt` を送出する．この例外で `with` を抜ける場合は `abort()` が終了処理を完了する． <span class="status status--mock">Mock only</span> |

## 状態画面と終了時の確認 { #status-screen }

- `Session.launch(..., screen="auto")` が既定です．標準出力が端末なら，Richのnode状態表とmessage欄を別threadで10 Hzで更新します．対話CLIは別の [Textual操作画面](../operator-screen.md) を使います．
  - `screen=False` で表示を切れます．pipeなど標準出力が端末でない場合，既定では表示しません．
  - scriptの `print()` は画面の上に出ます．画面はkeyを読まないので，`input()` や API 呼び出しで操作できます．CLI の `record` のようなkey操作は追加しません．
  - 保存結果と品質の警告もmessage欄に出ます．
- `operator="auto"` が既定です．標準入力が端末なら，終了前に leader と follower の腕を支える確認を出します．
  - 腕を支えてから Enter を押すと，follower のtorqueも切って終了します．
  - `hold` と入力すると，follower は保持を続けたまま終了します．
  - follower が `torque: false` のときは，leader の確認だけを出します．
  - 確認文は機器の性質から作ります．支える機器（`falls`）と物を外す機器（`lets_go`）を名前で示し，保持できる follower がなければ，`hold` は脱力せずに終了することを示します（その follower は保持しないかもしれません）．`s.release_note()` で，`release` の前にすることを文字列で得られます．`release(confirm=False)` は，これを添えた `HardwareError` を出します．
  - `operator=None`，または標準入力が端末でない場合は，この確認を出さず，follower は保持を続けます．`screen=False` だけでは確認は無効になりません．
  - 保持を続けた follower は，電源を切る前に腕を支えるか安全な姿勢に下ろしてください．

## task名の自動命名 { #task-names }

`task` には，文字列のほか，`EpisodeInfo` を受け取って文字列を返す関数を渡せます．

| `EpisodeInfo` の項目 | 中身 |
| --- | --- |
| `index` | 保存待ちがすべて成功した場合の次のdataset内の番号（`next_info()` は保存済みと保存待ちの数を足す） |
| `number` | このSessionで保存した数と，受け付け済みで結果を待つ保存の数の合計 |
| `dataset` | datasetの名前（`repo_id` の `/` より後ろ．有効なoptionの名前が付く．例：`rakuda2-digit`） |
| `previous` | この Session で保存した task の一覧 |

```python
import itertools

objects = itertools.cycle(["cup", "bottle", "sponge"])

with Session.launch("rakuda2") as s:
    s.wait_ready()
    for _ in range(9):
        s.record(lambda info: f"pick up the {next(objects)}", seconds=20)
```

```python
# 番号つき，操作者に毎回たずねる，など
s.record(lambda info: f"trial {info.index:03d}", seconds=20)
s.record(lambda info: input(f"task for episode {info.index}: "), seconds=20)
```

- 決まった task の文字列は，LeRobotDataset の各frameの `task` に保存されます．
- 学習のときは，そのまま言語指示として使えます．

## 細かく操作する { #step-by-step }

- `start(task)`，`stop()`，`save()`，`discard()`，`estop()`，`release(confirm=True)` を，1 つずつ呼べます．
- <span class="status status--mock">模擬のみ</span> [background保存](../../data/recording.md#background-saving) の結果と操作を以下に示します．

| 呼び出し・項目 | 動作 |
| --- | --- |
| `save(timeout=300, *, label=None, note=None, wait=None, fields=None)` | `label`・`note`・`fields` は [episodeごとの記録](../../policy/evaluation.md#labels-python) に残る．`fields` は [実験](../configuration/index.md#experiments) の `fields` より優先し，値を `None` にした項目は外れる．`wait=None` は `background_save` に従う．`wait=True` はこのepisodeの確定した保存結果を待つ．`background_save: false` では常に書き込み完了を待つ． |
| `EpisodeResult.pending` | background保存では既定の `save()` と，保持するepisodeに対する `record()` が `pending=True`，`saved=False`，`index=None` の結果を返す．保存済みepisodeの番号は確定した結果から取得する． |
| `discard(*, aborted=None, fields=None)` | 途中のepisodeを破棄します．`aborted={"ended": "fault", "node": "...", "reason": "..."}` を渡すと，途中で終わった回として，結果を `fields` とともに [途中で終わった回](../../data/recording.md#aborted-runs) に残します．`record` は自動で渡します．保存できない値なら，結果を残さずepisodeを破棄してから `ValueError` を上げます．<span class="status status--mock">模擬のみ</span> |
| `wait_saves(timeout=None) -> list[EpisodeResult]` | このSessionで保存待ちに入れたepisodeの結果を，未回収の完了分も含めて受け付け順に集める．対象の保存がすべて終わってから，失敗があれば `SessionError` を上げる．`report["results"]` に成功分，`report["failures"]` に失敗分が入る．background保存の失敗報告では，`error` に全文，`cause` に例外の型とmessage，`kept` に保持したspoolのpathが入る．timeoutは `SessionError` になり，結果は後から取得できる． |
| `pending_saves` | 保存中と保存待ちを合わせたrecorderの最新報告値． |
| `save_failures` | Sessionが読み取った保存失敗messageのコピー．以前の実行から残ったepisodeの再保存失敗も含む．`wait_saves()` や `close()` の後も確認できる．<span class="status status--mock">模擬のみ</span> |

- 状態を見る：
  - `status()`：各nodeの最新の状態．
  - `latest(name)`：起動のときに名前を渡したnodeの，最新の関節値や画像（[robotの状態をscriptから読む](#latest)）．<span class="status status--mock">模擬のみ</span>
  - `episode_id: int | None`：直近に成功した `start()` のcommand ID（読み取り専用）．初回の開始前は `None`．`stop()`・`save()`・`discard()` の後も参照できる．<span class="status status--mock">Mock only</span>
  - `roboloom.runtime.session.steps_done(status, episode=None) -> int`：取得した状態に含まれる最大の `step`．episode中に `episode=s.episode_id` を渡すと，IDが一致するnodeの報告だけを数える．一致する報告が届くまではゼロを返す．`episode` を省略すると全報告を対象とする．<span class="status status--mock">Mock only</span>
  - `stop_request -> dict | None`：直近に始めたepisodeを終えるよう [hookが求めた](../../policy/hooks.md#requests) こと．`hook` と `reason` が入る．`record` は，そのとき自分でepisodeを終える．`label` や `keep` の中でも，理由をここで読める．`start` と `stop` の間を自分のloopで回すときは，これを確かめて `stop` を呼ぶ（ほかにepisodeを終えるものはない）．次の `start` まで残る．<span class="status status--mock">模擬のみ</span>
  - `reports()`：未読の報告．robot のmodeの変化など．
  - `failed_nodes() -> list[str]` は `dora.log` の改行まで揃った行から，異常終了した node ID を発生順に重複なく返します．追記した byte を読み，log が短くなったときや置き換わったときは先頭から読みます． <span class="status status--mock">模擬のみ</span>
- commandが拒否されたとき（leader が揃っていないなど）は，`SessionError` になります．
  - `start` は，記録中，`save`・`discard` を待つ停止中，同期保存中，または[記録開始の条件](../../data/recording.md#recorder-start-checks)を満たさないときに拒否されます．recorderが受けられなかった `start` がfollowerと方策に届いた場合は，それらも止めます．
- `record` は，controllerが失敗した場合，followerがFAULT・ESTOPになった場合，または現在のepisodeで方策が途中停止した場合に，episodeを破棄して `EpisodeFailed`（`SessionError` の一種）を上げます．recorderが開始を受け付けた後の方策による開始拒否も検出します．teleopによる介入中はepisodeが続きます．`EpisodeFailed.ended` と `.node` に，終わった理由とnodeが入ります（[途中で終わった回](../../data/recording.md#aborted-runs) と同じ値）．<span class="status status--mock">Mock only</span>
- node が異常終了しても dataflow が稼働中なら，`send()` で `stop`・`discard`・`save`・`release`・`quit` を送れます．`stop`・`discard`・`save` には稼働中の recorder が必要です．`send()` で送るほかの command は，node 名，log の path，直近の error 行を含む `SessionError` になります．`send()` が返した ID をそのまま `wait_report()` に渡すと，応答待ちにも同じ障害時の条件を適用します．`estop()` は FIFO に直接送ります． <span class="status status--mock">模擬のみ</span>
- `record()` の途中で node が異常終了すると，recorder が稼働中なら episode を破棄し，`SessionError` を上げます．`close()` では未処理の episode を破棄し，指定に従って release と quit を送れます． <span class="status status--mock">模擬のみ</span>
- `Session.launch` を呼んだprocessが終わると，どう終わった場合でも（強制終了，例外，端末を閉じた），dataflowは記録中のepisodeを破棄し，followerを保持させて終わります．`close()` を呼ばずに放置しても，robotが方策で動き続けることはありません．`multiprocessing` などで作った子processが残っている間は，終わったと見なされません．
- `home(timeout=None, *, pose=None)` は各設定の既定姿勢へ動かします．`pose` に名前を渡すとその姿勢を選びます．`timeout`（秒）または設定の timeout まで到着を待ち，拒否時や未到着時は `SessionError` になります．停止の直後は，すべての follower の状態が停止を伝えるまで，最大1秒待ってから送ります．latch した follower，まだ追従している follower，1秒以上報告のない follower があれば移動を拒否し，どの機器も動きません． <span class="status status--mock">模擬のみ</span>
- `begin_home(pose=None) -> tuple[int, float]` は移動を指示し，monotonic clock の送信時刻（ns）と設定中の最大 timeout（s）を返します．待ち方と拒否の条件は `home` と同じです．`home_waiting(sent_ns)` で到着待ちの node を確認できます．
- `record(..., home: bool | str = False)` は `False` なら移動を省き，`True` なら既定姿勢，姿勢名ならその姿勢へ episode の前に動きます．
- `load_policy(kwargs=None, *, factory=None, timeout=120)`：episode の外で別の方策を読み込み，使えるようになったら戻ります．`kwargs` は，今の方策を読み込んだときのものに重ねます．`factory` を渡すと空から始まります．まだ続いている推論があれば，先にその終わりを最長30秒待ちます．断られたとき（今の方策は使えます）と，`timeout` 秒を過ぎたとき（読み込みは続きます）は，理由を付けて `SessionError` を上げます．[別の方策の読み込み](../../policy/run.md#load-policy) <span class="status status--mock">Mock only</span>
- `teleop()`，`policy()`，`stop_teleop()`：方策に `teleop:` があるとき，leaderに切り替え（episodeの前，または途中の介入），方策に戻し，episodeの外のteleopを終えます．停止の直後の `teleop()` は `home` と同じように待ちます．episodeの途中では待ちません．詳しくは [teleopと介入](../../policy/intervention.md#teleop) を参照してください．
- すべてのcontrollerが操作者の入力に従う構成では，`teleop()` は `start` と同じように準備状態と姿勢合わせを確認し，記録せずにfollowerを入力に従わせます．`stop_teleop()` はすべてのfollowerが保持状態になるまで待ちます．teleop中は `home()` の前に呼び出します．詳しくは [episodeの外でのteleop](../../controllers/index.md#teleop) を参照してください．<span class="status status--mock">Mock only</span>

```python
s.start("wipe the table")
while not task_done():
    print(s.status()["follower"]["fields"]["mode"])
    time.sleep(0.5)
stopped = s.stop()
s.save(wait=True) if stopped.ok else s.discard()
```

## robotの状態をscriptから読む { #latest }

<span class="status status--mock">模擬のみ</span> `status()` には関節値と画像が入りません．起動のときに読みたいnodeの名前を渡すと，それぞれの最新のsampleを `latest` で読めます．`on_tick` が `True` を返すと，そこでepisodeを終えます．

```python
import numpy as np

from roboloom import Session

with Session.launch("rakuda2", latest=["follower", "camera"]) as s:
    s.wait_ready()
    joint = s.cfg.followers["follower"].joint_names.index("r_arm_sh_pitch1")

    def raised(status) -> bool:
        now = s.latest("follower")
        return now is not None and now.values["observation.state"][joint] > 2600

    def verdict(stopped) -> str:
        image = s.latest("camera").values["observation.images.camera"]
        return "success" if np.mean(image[..., 0]) > 100 else "failure"

    s.record("pick up the cup", seconds=30, on_tick=raised, label=verdict)
```

| 呼び出し・引数 | 動作 |
| --- | --- |
| `Session.launch(..., latest=[...])` | 記録するfollower，入力，sensor，estimatorの名前（`None`：なし）．ほかの名前は，何も起動しないうちに `ConfigError` になる．dataflowに `latest` というnodeを1つ足すので，同じ名前のnodeは使えない．渡さなければdataflowは変わらない |
| `latest(name) -> Latest \| None` | 最新のsample．最初の1つが届くまでは `None`．`on_tick`，`keep`，`label` の中でも，episodeの間でも使える．起動のときに渡していない名前は `ConfigError`，dataflowが終わった後は `SessionError` になる |
| `Latest.values` | datasetにそのnodeから記録する値．[特徴量の名前](../dataset-features.md#observation) で引く．`observation.state` に入るのは，そのfollowerの関節だけ |
| `Latest.payload` | nodeが送ったままのsample．followerなら `positions`，`target`，`mode` など |
| `Latest.capture_ns`，`Latest.age_ms` | 取得した時刻（`time.monotonic_ns()`）と，それから経った時間．送らなくなったnodeは最後のsampleが残るので，経った時間を確かめる |
| `record(..., on_tick=...)` | `tick_s`（既定は0.2 s）ごとに `status()` を渡して呼ぶ．`True` を返すとepisodeを終え，時間が来たときと同じように，残すかの判断，成否の記録，保存へ進む．ほかの値（`None` や回数）なら記録を続ける |

- `latest` のnodeは最新のsampleだけを受け取り，scriptはその写しを読みます．scriptが遅くても，制御も記録も待たされません．
- `on_tick` を安全のための制限に使わないでください．1秒に数回しか動かず，episodeを終えるだけです．指令は [follower](../configuration/followers.md) の制限が1つずつ確かめます．

## 方策・評価・episodeの選別 { #guides }

- 方策で動かす：[方策で動かす](../../policy/run.md)
- 評価の成否を残す：[評価の成否](../../policy/evaluation.md#labels)
- 残すepisodeを選ぶ（`keep`）：[残すepisodeを選ぶ](../../data/recording.md#choosing-episodes)

## sensor選択 { #sensor-selection }

`load_config(..., sensors=[...], observe=[...])` と `Session.launch(..., sensors=[...], observe=[...])` で，起動・記録するsensorと方策の観測を独立に指定します．`None` は設定の既定，`[]` は選択なしです．followerの状態は常に渡します．`RobotConfig` を渡す場合は `load_config` で選択を確定してください（`Session.launch` は追加の選択の引数を拒否します）．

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

- 未選択のsensorの YAML は読み込みません．起動していないsensorの観測を指定するとerrorです．
- 左右の DIGIT を含め，optionで追加されるsensorも個別に選べます．選択はoptionを適用したあとで解決します．
- 任意のsensorは `{file: nodes/audio.yaml, default: false}` と宣言します．従来の文字列のpathは既定で有効です．
- `observe` に含めないsensorも，起動すれば記録します．

CLIでの指定は [CLI のsensor選択](../cli.md#sensor-selection) に，規則は [sensor選択](../configuration/sensors.md#sensor-selection) にあります．[音声](../../sensors/audio.md) も参照してください．

## 1つのprocessで動かす：InProcessSession { #inprocesssession }

- `InProcessSession` は，robotのbus，sensor，controller の呼び出しを，すべて呼び出し側のthreadで行います．
- 使いどころ：
  - 試験
  - 模擬
  - sensorの少ない簡単な機体
- 動かせるfollowerは1台です．followerが複数ある設定は `Session` で動かします．
- `save_episode(label=None, note=None, fields=None)` は常に同期保存します．dataflow用のrecorder YAMLでbackground保存が有効な場合も同じです．戻り値は，保存した行数です（episodeの番号ではありません）．
- 方策を `step(policy=...)` に直接渡せます．
  - ただし，方策やsensorが遅いと，制御の周期も遅れます．
- 実機の Rakuda-2 は，`Session` で動かします．
  - motorを制御する leader（triggerのばね，重力補償）を使う設定では，`from_yaml` を拒否します．
  - 方策の controller や，timerで動くかsensorを読む[自分のcontroller](../../contribution/index.md#own-controllers)を使う設定でも，`from_yaml` を拒否します．
  - [ほかのnodeから計算するsensor](../../sensors/index.md#derived)がある設定も拒否します．`sensors` にそのsensorの読み取り関数を渡せば使えます．
- `InProcessSession.from_yaml(path, *, options=None, mock=None, sensors=None, dataset=None)` の `options`・`mock` は `load_config` と同じ意味です．

deviceやrepository内のsample fileを使わない模擬例です．`record` extraが必要です．この例の関節範囲・速度を実機へ流用しないでください．

```python
from roboloom import InProcessSession
from roboloom.drivers.mock import MockBus

with InProcessSession.from_components(
    robot="my-mock",
    bus=MockBus(dimension=2),
    joint_names=["j1", "j2"],
    unit="count",
    limits=[
        {"name": "j1", "min": 0, "max": 4095, "max_speed": 3000, "max_jump": 400},
        {"name": "j2", "min": 0, "max": 4095, "max_speed": 3000, "max_jump": 400},
    ],
    controller=lambda obs: [2048, 2048],
    output="datasets/my-mock",
    repo_id="local/my-mock",
) as session:
    session.start_episode("handover")
    session.run(3.0)
    session.stop_episode()
    session.save_episode()
```

実機の収集手順は [Rakuda2：teleopで収集](../../tutorials/rakuda2/collect.md) を参照してください．

## API { #api }

::: roboloom.Session
    options:
      heading_level: 3

::: roboloom.EpisodeInfo
    options:
      heading_level: 3

::: roboloom.EpisodeResult
    options:
      heading_level: 3

::: roboloom.Latest
    options:
      heading_level: 3

::: roboloom.EpisodeFailed
    options:
      heading_level: 3

::: roboloom.SessionError
    options:
      heading_level: 3

::: roboloom.InProcessSession
    options:
      heading_level: 3

::: roboloom.load_config
    options:
      heading_level: 3

::: roboloom.resolve_config
    options:
      heading_level: 3

::: roboloom.init_project
    options:
      heading_level: 3

::: roboloom.Sample
    options:
      heading_level: 3

## 例外 { #errors }

::: roboloom.RoboloomError
    options:
      heading_level: 3

::: roboloom.ConfigError
    options:
      heading_level: 3

::: roboloom.HardwareError
    options:
      heading_level: 3

::: roboloom.SetupError
    options:
      heading_level: 3

::: roboloom.errors.Cancelled
    options:
      heading_level: 3
