# 評価と再生

方策を走らせた回の成否を残す方法，記録したepisodeで方策とhookを確かめる方法，記録した行動を方策の経路で再生する方法です．

## 評価の成否を残す { #labels }

`roboloom infer --task <text>`（Pythonでは `record`）で保存した回は，評価のdatasetに入ります．それぞれの回が成功したかどうかは，episodeごとの記録（datasetの `meta/roboloom_episodes.jsonl`）に残せます．

```bash
uv run roboloom infer --seconds 30 --episodes 10 --confirm --task "pick up the cup"
uv run roboloom label --with policy 3 failure --note "つかみ損ねた"   # あとから，episode 3に
uv run roboloom label --with policy last success                       # いちばん新しい保存済みのepisodeに
uv run roboloom check-dataset --with policy                            # labels: 7 success, 3 failure, ...
```

- `--confirm` を指定した場合，episodeが止まったら操作画面で `y`（成功）か `n`（失敗）を押すと，成否を付けて保存できます．操作画面の入力欄か `--plain` のpromptで `save success`・`save failure` を入力しても同じです．`save` なら成否なしで保存し，`discard` なら同じepisode番号でやり直します． <span class="status status--mock">模擬のみ</span>
- `roboloom run` で記録したepisodeは，操作画面で同じsave commandを入力するか，別端末から `roboloom session save success` を送れます．Pythonでは `record(..., label=...)`・`save(label=...)` を使います．
- あとから付ける・付け直すときは `roboloom label [robot] <episode> success|failure` を使います（[CLI](../reference/cli.md#label)）．`<episode>` はdatasetでの番号です．画面とlogには，今回の実行での番号（`episode 3/10`）と並べて `dataset episode 42` と出ます．`last` は，いちばん新しい保存済みのepisodeを指します <span class="status status--mock">模擬のみ</span>．`roboloom check-dataset` はdataset全体の成否の数を（[CLI](../reference/cli.md#check-dataset)），`roboloom results` はtask，方策，条件ごとの数を表示します（[成績を数える](#results)）．
- 記録には，その回の方策の状態（推論時間 `infer_max_ms`，非同期の推論で遅れて捨てた手数 `dropped`，error）と，recorderの指標も入ります．項目は [episodeごとの記録](../data/recording.md#episode-records) にあります．
- 保存した方策episodeの `controllers.<controller>.policy` に，読み込んだfactoryとkwargs，またはserverの接続設定が入ります．<span class="status status--mock">Mock only</span> [記録される方策のmetadata](run.md#policy-metadata)
- 途中で終わった回（ESTOP，FAULT，方策の失敗）は保存されません．結果は別のfile `meta/roboloom_aborted.jsonl` に残り，`roboloom check-dataset` が件数を別の行に出します．これを数えないと，途中で止める回の多い方策ほど成績がよく見えます．<span class="status status--mock">模擬のみ</span> [途中で終わった回](../data/recording.md#aborted-runs)
- このfileをLeRobotは読みません．学習には影響しません．

### 条件と失敗の種類 { #fields }

<span class="status status--mock">模擬のみ</span> 物体，初期位置，失敗の種類などを，名前と値の組（`fields`）としてepisodeごとに残せます．

```bash
uv run roboloom label --with policy 3 failure --field object=cup --field cause=slip
uv run roboloom label --with policy 3 --field cause=drop    # 1項目だけ直す．成否はそのまま
uv run roboloom label --with policy 3 --field cause=        # 消す
```

| 付ける場所 | 書き方 |
| --- | --- |
| 操作画面，`--plain`，`--confirm` のprompt | `save failure cause=slip object="red cup"` |
| 別の端末 | `roboloom session save 'failure cause=slip'` |
| Python | `record(..., fields=...)`，`save(fields=...)`（[Pythonから](#labels-python)） |
| 実験のすべてのepisode | [実験file](../reference/configuration/index.md#experiments) の `fields` |
| 保存のたびにリストから選ぶ | 実験fileの `field_choices` |
| あとから | `roboloom label ... --field name=value`（[CLI](../reference/cli.md#label)） |

```yaml
# configs/roboloom/drawer.yaml
fields: {object: cup, distance_cm: 5}           # すべてのepisodeの記録に入る
field_choices: {cause: [slip, drop, timeout]}   # 保存のたびに操作画面が尋ねる
```

- 保存のときに付けた値は，実験の `fields` より優先します．`object=mug` はそのepisodeだけ値を置き換え，`object=` は項目を外します．[途中で終わった回](../data/recording.md#aborted-runs) にも，実験の `fields` が入ります．
- `field_choices` があると，操作画面は保存の前にリストを開きます（[保存のときに尋ねる項目](../reference/operator-screen.md#field-choices)）．`record` と `infer` でepisodeごとに尋ねるには，`--confirm` が要ります．なければ尋ねずに保存します．選んだ値の型は変わりません（`5` は数のまま）．操作画面や `--confirm` のpromptで，リストにある値を入力したときも同じです．
- 名前は64文字以内で，`=` を含められません．値は文字列，有限の数，`true`・`false` のどれかです．入力した値は文字列として残ります．1 episodeの項目は，JSONにして全部で2048 byteまでです．
- それ以外は保存の前に拒否します．episodeは残るので，直して保存できます．

### 成績を数える { #results }

<span class="status status--mock">模擬のみ</span> `roboloom results` は，回ごとの表を出し，成功数をtask，方策，項目ごとに数えます（[CLI](../reference/cli.md#results)）．datasetのmetadataだけを読みます．

```bash
uv run roboloom results --with policy                       # task，方策，すべての項目ごと
uv run roboloom results --with policy --by policy object    # 指定したものだけ
uv run roboloom results --with policy --csv results.csv     # 1回1行の表もfileに書く
```

```text
dataset: .roboloom/rakuda2/datasets/rakuda2-eval
episode  result      frames  policy  task             fields      note
      0  success        571  A       pick up the cup  object=cup
      1  failure        448  A       pick up the cup  object=mug  missed the grasp
      2  success        393  B       pick up the cup  object=cup
      3  unlabelled     451  B       pick up the cup  object=mug
      -  aborted        132  B       pick up the cup  object=mug  estop: follower is ESTOP

policies:
  A  my_lab.policies:load  checkpoint=/data/act/050000
  B  my_lab.policies:load  checkpoint=/data/act/100000

all runs: success 2/3 (67%), 2/4 (50%) counting 1 aborted, 1 unlabelled

by policy:
  A  success 1/2 (50%)
  B  success 1/1 (100%), 1/2 (50%) counting 1 aborted, 1 unlabelled

by object:
  cup  success 2/2 (100%)
  mug  success 0/1 (0%), 0/2 (0%) counting 1 aborted, 1 unlabelled
```

- 成功率には，必ず回数を並べます．[途中で終わった回](../data/recording.md#aborted-runs) があるときは，成否を付けたepisodeの中での率と，途中で終わった回を成功しなかった回に含めた率の両方を出します．成否のないepisode（unlabelled）は，どちらにも入りません．
- 方策はfactoryと `kwargs` で見分け，A，B，…と名付けます．表の下に，違いのある引数だけを並べます．方策serverは，addressと，方策の `describe()` が返す内容で見分けます．同じpathのcheckpointを上書きした場合は，同じ方策として数えます．
- `unknown` は，[metadata](run.md#policy-metadata) が記録されていない方策です（以前の版で記録したものなど）．teleopで記録したepisodeには方策がありません．
- 項目の値は文字列として比べます．Pythonから渡した `3` と，入力した `3` は同じ組になります．`not given` は，その項目のない回です．

### Pythonから { #labels-python }

- `record(..., label="success")` と `save(label="failure", note="...")` で，保存するepisodeに成否（`success` か `failure`）とメモを付けられます．
  - `record` の `label` には，停止したepisode（`result`）を受け取って成否を返す関数も渡せます．`None` を返すと成否を付けません．
    関数の中で，最後の画像や関節値を [`latest`](../reference/python-api/session.md#latest) で読めます．<span class="status status--mock">Mock only</span>
  - `success`・`failure` 以外の文字列は，保存の前に `ValueError` になります．
- `record` と `save` の `fields` には，名前と値の組を渡します（例：`fields={"object": "cup", "distance_cm": 5}`）．`record` では，停止したepisodeを受け取って組を返す関数も渡せます．値はrobotが動く前に検査します．関数が返した値は停止のあとに検査し，正しくなければepisodeを破棄します．<span class="status status--mock">模擬のみ</span>
- recorderはdatasetへの書き込みが終わってから，成否の有無にかかわらず [episodeごとの記録](../data/recording.md#episode-records) を追記します．[background保存](../data/recording.md#background-saving) <span class="status status--mock">模擬のみ</span> では，記録を読む前に `wait_saves()` を呼ぶか，1 episodeなら `save(wait=True)` で保存完了を待ちます．
- 成否や `fields` をあとから付ける・付け直すときは，`roboloom.recording.episodes.label(...)` も使えます（[Python API：記録](../reference/python-api/recording.md)）．

```python
from roboloom.recording import episodes

for k in range(10):
    s.record(
        "pick up the cup",
        seconds=30,
        label=lambda ep: "success" if cup_lifted() else "failure",
    )
s.wait_saves()
records = episodes.read(s.cfg.output)
print(episodes.summary(s.cfg.output, s.episodes))
# labels: 7 success, 3 failure, 0 not labelled (70% of the labelled)
```

`roboloom results` の中身の関数は `roboloom.recording.results` にあります（[Python API：記録](../reference/python-api/recording.md#results)）．

```python
from roboloom.recording import results

rows = results.table(".roboloom/rakuda2/datasets/rakuda2-eval")
for group in results.tally(rows, "policy"):
    print(group.policy_kwargs, group.describe())
results.write_csv(rows, "results.csv")
```

## 記録したepisodeで方策を確かめる <span class="status status--mock">模擬のみ</span> { #check-policy }

`roboloom check-policy` は，記録したepisodeの行を，`roboloom infer` と同じ方策のcontrollerを通して方策とhookに渡し，その指令を記録した行動と比べます．robotを動かす前に，観測の名前・形・単位が合うか，推論に何msかかるか，hookがどの行で行動を変えるかが分かります．deviceを開かず，dataflowも起動しません．

```bash
uv run roboloom check-policy --experiment cup \
    --dataset .roboloom/rakuda2/datasets/rakuda2 --episode 3 --out outputs/check
```

```mermaid
flowchart LR
  row["記録した行<br/>（状態，画像，入力）"] --> infer["policy.infer()<br/>履歴，chunk"]
  infer --> hold["hold"] --> hooks["hook"] --> speed["補間，<br/>max_speed"]
  speed --> compare["記録した行動と<br/>比べる"]
  row -. "方策の行動によらず次の行へ" .-> row
```

次のような要約を表示します．

```text
policy: my_lab.policies:load_act
episode 3 of /home/me/lab/.roboloom/rakuda2/datasets/rakuda2: 356 rows, 15 fps, task 'pick up the cup'
actions: 356 at 15 Hz
open loop: the policy's actions do not change the next observation
inference: 45 calls, p50 21.4 ms, p95 24.0 ms, max 310.2 ms (first 310.2 ms; one action lasts 66.7 ms)
hooks changed 15 of 356 actions (rows 120-134)
  release_gate: changed 15, 0 errors, max 0.4 ms
what the hooks said and asked for (nothing was done):
  row 121, release_gate: asks for teleop (the object slipped)
difference from the recorded action (mean, max):
  joint                                  policy              command  unit
  follower.torso_yaw                       hold          0         0  dynamixel_count
  follower.r_arm_grip            11.2      80.6      14.9       310  dynamixel_count
  ...
rows: outputs/check/rows.parquet
```

- **open loop**です．方策が何を出しても，followerは記録のとおりに動いたものとします．どの行動も，記録した目標から始まります．`history["action"]` と，hookの `ctx.held`・`ctx.previous` も記録した行動です．実機では方策自身の行動で次の観測が決まるので，記録との差が小さくても，実機で成功するとは言えません．
- **時刻は記録のもの**で，推論の間は進みません．推論時間は測りますが，遅い方策の遅れは再現しません．記録の途中でsampleが途切れた入力やsensorは，本番と同じく `stale_observation` になります．行は計算が終わりしだい次へ進むので，computerの時計（`time.time()` など）を読むhookや方策には，その速さで時間が進みます．`ctx.t_ns` と `observation["timing"]` は記録の時刻です．
- **記録した行動は，その行で最初に送った指令です．** 方策が補間つきで動かした記録では，まだ前の行動に近い値なので，同じ方策を渡しても，およそ1行動ぶんの差が出ます．
- **hookは本番と同じように動きます**．logを書くhookは，ここでも書きます．実機で走らせたときのlogと同じdirectoryに入ることもあります．commandは，始める前にhookの名前を表示します．困る場合は，hookの `kwargs` で別のpathを渡してください．episodeのeventには，記録したepisodeの番号と，`dataset_root` として一時directoryが入ります．
- **hookの要求は表示するだけです**．[`notify` と `request`](hooks.md#requests) を，出た行の番号と一緒に並べます．要求には，YAMLが許可しているかどうかも付けます．episodeは方策のまま続きます．本番と同じく，要求し続けるhookは1回と数えます．
- **動かないもの**：`FollowerSafety`（関節の範囲と飛びの検査），teleop，recorder．
- **断るもの**：`inference: async` と，controllerの観測・指令を同じ形と名前で記録していないdataset．errorに，合わない項目を並べます．
- 方策には，記録したtaskを渡します．画像はdatasetから読みます．動画で保存した画像は，cameraが出したものと少し違います．
- 本番と同じく，一時directoryで動きます．`kwargs` のpathは絶対pathで渡してください．
- 方策は，本番と同じGPUを使います．robotを動かしている間は実行しないでください．

方策が例外を出すか，`on_error: fail` のhookが失敗すると，そこで終わります．それまでの行は残り，tracebackを表示し，終了codeは1です．optionと `rows.parquet` の列は [CLI](../reference/cli.md#check-policy) にあります．

### Pythonから { #check-policy-python }

```python
from roboloom.config import load_config
from roboloom.policy.offline import check_policy

cfg = load_config("rakuda2", options=["policy"], mock=True)
result = check_policy(cfg, ".roboloom/rakuda2/datasets/rakuda2", episode=3)
print(result.describe())
changed = [row["row"] for row in result.rows if row["changed"]]
error = abs(result.column("policy") - result.column("recorded"))  # [actions, joints]
```

戻り値は `PolicyCheck` です（[Python API：方策](../reference/python-api/policy.md#offline)）．`check_policy` が戻るまで，processの作業directoryは一時directoryになります．

## 記録を再生する <span class="status status--mock">模擬のみ</span> { #replaying-a-recording }

`roboloom.policy.replay:load` は，記録した1 episodeの `action` を，観測に関係なくfollowerへ送ります．学習した方策と同じ経路（controller，速度の制限，補間，安全の検査）を通るので，modelなしでその経路を確かめられます．再生を記録すれば，その `observation.state` を元のepisodeと比べられます．

```bash
uv run roboloom infer rakuda2 --seconds 20 --home --task replay \
    --policy roboloom.policy.replay:load \
    --policy-kwargs "{\"path\": \"$PWD/.roboloom/rakuda2/datasets/rakuda2\", \"episode\": 0}"
```

- `path` は，記録したdatasetか，行動を並べた `.npy` file（`[T, n]`）です．絶対pathで書きます（[設定](run.md#configuration)）．`.npy` は，別の道具で記録したdataの関節の並びと単位を確かめるのに使えます．`stride: k` はk行おきに取ります（`rate_hz` は `dataset_fps / k`）．`horizon` はまとめて渡す手数です．
- datasetの行動の名前と周期を，読み込むときに構成と照らします．
- `inference: async` とは組み合わせられません（読み込むときに断ります）．再生は観測に関係なく行を順に返すので，並んでいる行動を入れ替えると，記録した行が飛びます．
- 始める前に，episodeの最初の姿勢へrobotを動かしてください（[home](run.md#home)）．`--home` には `nodes/policy.yaml` の `home:` が要ります．最初は `max_speed` を低くします．最後の行動のあと，followerはそこに留まります．
