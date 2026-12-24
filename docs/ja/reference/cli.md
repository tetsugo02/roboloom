# CLI

`roboloom` commandの一覧です．uv環境では先頭に `uv run` を付けます．`roboloom --version`（`-V`）で版を表示し，各commandの引数は `roboloom <command> --help` で確認できます．CLIは [Python API](python-api/index.md) の関数を呼んで結果を表示するだけの薄い層です．

## 設定とdeviceの選び方 { #choosing-the-configuration }

設定は機体ごとに1つ（`.roboloom/<robot>/config.yaml`）です．書式の `[robot]` は省略でき，`.roboloom/` の下に機体が1台だけならそれを使います．機体名（`rakuda2`）やYAML fileのpathも指定できます．ほかの位置引数を取るcommandでは，先頭の語が設定を指すときだけ設定として扱います（`roboloom commission follower` と `roboloom commission rakuda2 follower`，`roboloom session home` と `roboloom session rakuda2 home` はどちらも有効です）．

### 共通のoption { #common-options }

既定は実機です．設定を読むcommandの多くは，次の指定を受け付けます（各commandの表に「共通のoption」とあるもの）．

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `--with A,B` | 名前のリスト | — | 起動optionを有効にする（`requires` も有効になり，`conflicts` は無効になる） |
| `--without A,B` | 名前のリスト | — | 起動optionを無効にする（`default: true` のものも．これを必要とするoptionも無効になる） |
| `--mock` | flag | 切 | 実機の代わりにmock deviceを使う |
| `--video-codec CODEC` | `av1`，`libsvtav1`，`h264` | recorder の YAML | `storage: video` の画像の codec（省略時は recorder の YAML，追記では保存済みの動画の codec，どちらもなければ H.264．[Video codec](configuration/recorder.md#video-codec)） |
| `--experiment NAME` | 名前かpath | — | 実験file（projectの `configs/roboloom/<NAME>.yaml` か，fileのpath）．robot，option，nodeへの上書き（方策など），保存先を与え，`launch`・`record`・`infer` では task，長さ，回数，home，保存確認も与える．command lineに書いた値が優先（[実験file](configuration/index.md#experiments)） |
| `--sensors A,B` | 名前のリスト | 設定の既定 | 起動・記録するsensor（`""` で選択なし．[sensor選択](#sensor-selection)） |
| `--observe A,B` | 名前のリスト | 方策の YAML の `observe` | 方策が観測するsensor（`""` で選択なし） |

`--hardware` は廃止しました．指定すると `--mock` を使うよう促すerrorになります．起動optionの定義と規則は [起動option](configuration/index.md#launch-options) を参照してください．

### 値を1つ変える（--set） <span class="status status--mock">模擬のみ</span> { #set }

`validate`，`launch`，`run`，`record`，`infer` は `--set PATH=VALUE` を受けます．fileを作らずに，nodeの値を1つ変えます．[実験file](configuration/index.md#experiments)の `nodes` に書くのと同じ働きで，何度でも指定できます．

```bash
uv run roboloom infer --experiment drawer \
  --set controllers.policy.rate_hz=5 \
  --set controllers.policy.kwargs.checkpoint=$PWD/outputs/drawer/step_20000.ckpt
```

| 部分 | 意味 |
| --- | --- |
| `PATH` | `<role>.<node>.<key>`．入れ子の値はkeyを続けて書く．または `recorder.<key>` |
| `VALUE` | JSON として読めれば JSON（`5`，`1e-4`，`true`，`null`），`[` か `{` で始まれば YAML，それ以外は文字列．`True` と `False` も真偽値として読む |

- **優先順位**：`--set`，実験file，robotの設定の順です．同じ値に2回指定すると，後の方を使います．`--observe` と `--video-codec` は，同じ値への `--set` より優先します．
- ほかの値は残ります．mappingは [`extends`](configuration/index.md#extends) の規則で重ねます．リストは全体を渡します（`--set 'controllers.policy.observe=[camera]'`．`name` か `group` を持つmappingのリストは，同じ名前の項目ごとに重ねます）．pathでリストの中は指せません．
- 検査は実験fileと同じです．未知のnodeとkey，`followers.*`，`recorder.max_age_ms` は拒否します．`kwargs` の下のkeyの誤りは，方策の `factory` にしか分かりません．
- 次のものも拒否します．
    - 実験fileがnode fileを指定しているnode
    - `--policy-kwargs` と `kwargs`，`--policy` と `factory` の同時の指定
    - [`backend: server`](../policy/remote.md) のときの `kwargs` と `factory`（方策を読み込むのはserverです）
- 保存したdatasetの `meta/roboloom_config/` に，重ねたあとの値と，指定した内容（`set`）が残ります．

## launcher { #launcher }

端末で `roboloom`（または `roboloom launch`）を実行すると，まずrobotの一覧が開きます．`.roboloom/<robot>/config.yaml` を持つrobotを，dataset名と既定で有効なoptionつきで並べます．`run`・`record`・`infer` も，端末では `--with`・`--without`・`--experiment`・`--plain` のどれも指定しなければ先にlauncherを開き，commandの引数を初期値にします．`roboloom` と `roboloom launch` は，どのoptionを付けても必ずlauncherを開きます．付けたoptionは[初期値](#launch)になるだけです．画面とkeyは [操作画面のlauncher](operator-screen.md#launcher) を参照してください．

端末から実機で起動する前に，CLIは各Dynamixel nodeのEEPROM（Operating Mode，Current Limit）を選んだoptionと比べます．違いがあれば差分を表示し，操作者の確認後に書き込みます（[`roboloom commission`](#commission) と同じ手順です）．たとえば `gravity` を有効・無効にするとleaderのOperating Modeが変わります．

## runの操作 { #run-operations }

起動した `run` は，操作画面か [`roboloom session`](#session) で次の操作を受けます．

| 入力 | 動作 |
| --- | --- |
| `start <task>` | 準備状態を確認し追従・記録を始める |
| `stop` | 追従・記録を止める（保存は別操作） |
| `save` | 停止したepisodeを保存する．既定では保存待ちに入れた時点で応答する．[background保存](../data/recording.md#background-saving) <span class="status status--mock">模擬のみ</span> |
| `discard` | episodeを破棄する |
| `teleop` | followerを操作者の入力に従わせる．利用条件は [episodeの外でのteleop](../controllers/index.md#teleop)（<span class="status status--mock">Mock only</span>）と [teleopと介入](../policy/intervention.md#teleop) を参照． |
| `policy` | episodeの途中で，leaderから方策へ戻す．`teleop:` のある方策だけで使える．[teleopと介入](../policy/intervention.md#teleop) を参照． |
| `stop_teleop` | episodeの外でteleopを終え，followerを保持する．[episodeの外でのteleop](../controllers/index.md#teleop)（<span class="status status--mock">Mock only</span>）と [teleopと介入](../policy/intervention.md#teleop) を参照． |
| `load_policy [factory=<module:callable>] [kwargs.<key>=<value> ...]` | episode の外で，動いている dataflow に別の方策を読み込む．[別の方策の読み込み](../policy/run.md#load-policy) <span class="status status--mock">Mock only</span> |
| `release` | 支持確認後に追従を止め，通電している入力機器とfollowerを脱力する |
| `home [NAME]` | 設定の既定姿勢または指定した姿勢へゆっくり動く．駆動する leader は follower と一緒に動き，到着後に通常の制御へ戻る．追従中の follower や，1秒以上報告のない follower があれば拒否する．follower の報告は1秒に4回なので，`run --plain` や `roboloom session` で `stop` の直後に送った `home` は拒否されることがある．そのときはもう一度送る |
| `estop` | 非常停止する |
| `quit` | 終了確認を開く．Cancel・follower保持・optionを選び直す・支持確認後の脱力から選ぶ |

操作画面では，停止と保存を1回で行う `finish [success|failure]` も使えます．操作の [key](operator-screen.md#key-map) も変えられます． <span class="status status--mock">模擬のみ</span>

Textual は状態別の操作ボタンを表示し，拒否時に理由を示します．Ctrl-L で編集可能な command 欄を開き，Ctrl-G で非常停止します．Ctrl-Q は Cancel を選んだ状態で終了確認を開きます．Ctrl-C は ESTOP を送り，follower を保持して終了します． <span class="status status--mock">Mock only</span> `tune-gravity` を含む終了時の動作は [操作画面](operator-screen.md#exit-confirmation) を参照してください．

`run --plain` は行入力を維持し，`record --plain`・`infer --plain` はepisodeを自動で開始します．非TTYでも同じ経路を使います．`--confirm` のpromptには標準入力にTTYが必要です．`tune-gravity` はdeviceを開く前にTTYを要求します．Python APIのRich表示と確認は従来どおりです．

plain modeの `record`・`infer` は，episodeの開始条件を待つ時間が1秒に達すると，標準出力に `waiting: <reason>` を表示します．以降，理由が変わった場合は最新の内容を最大5秒に1回表示します．<span class="status status--mock">模擬のみ</span>

plain modeではSessionの通知を `[level] note` の形式で標準エラー出力に表示します．中断時も保存待ちの処理が終わるまで待ち，失敗があれば標準エラー出力に一覧を表示し，非ゼロの終了codeを返します．background保存の失敗時には，保持されたspoolのpathがあれば表示します．<span class="status status--mock">模擬のみ</span>

| plain session の終了 | 動作 |
| --- | --- |
| Ctrl-C | 直ちに ESTOP を送り，未処理の episode を破棄し，確認なしで follower の torque を維持したまま終了する．標準エラー出力に `interrupted: followers hold (ESTOP); restart to continue` を表示し，保存待ちの処理が失敗した場合も終了 code は `130`． <span class="status status--mock">Mock only</span> |
| EOF または `quit` | session を閉じる．標準入力が TTY で機器の確認が必要な場合は，torque と脱力について確認する． |

`stop` は脱力操作ではありません．`FAULT` / `ESTOP` / `RELEASED` は自動復帰しません．実機の開始・終了手順は [Rakuda2：teleopで収集](../tutorials/rakuda2/collect.md) にあります．

## sensor選択 { #sensor-selection }

`--sensors camera,audio --observe camera` で，起動・記録するsensorと方策が観測するsensorを独立に選びます．空の選択は `--sensors "" --observe ""` です．launcherにはsensor起動と方策の観測の独立したチェック欄があり，前回の選択を保存します．規則は [sensor選択](configuration/sensors.md#sensor-selection) に，Python から選ぶ例は [Session](python-api/session.md#sensor-selection) にあります．

## commandの一覧 { #commands }

| command | 用途 |
| --- | --- |
| [`launch`](#launch) | launcherを開く（`roboloom [robot]` と同じ） |
| [`init`](#init) | 機体設定を生成する |
| [`skills`](#skills) | coding agent向けのskillを入れる・確かめる |
| [`validate`](#validate) | deviceを開かず設定とdataflowを検証する |
| [`run`](#run) | 操作画面で収集する |
| [`record`](#record) | 一定の長さのepisodeを収集する |
| [`infer`](#infer) | 方策でepisodeを走らせる |
| [`session`](#session) | 起動済みの `run` へ操作を送る |
| [`serve-policy`](#serve-policy) | 方策を別のprocessから提供する |
| [`check-policy`](#check-policy) | 記録したepisodeで方策とhookを確かめる |
| [`check-dataset`](#check-dataset) | 記録したdatasetを検査する |
| [`delete-episodes`](#delete-episodes) | 一部のepisodeを除いたdatasetを作る |
| [`label`](#label) | 保存済みのepisodeに評価の成否を付ける |
| [`results`](#results) | 評価の成功数を，task・方策・項目ごとに数える |
| [`convert-handheld`](#convert-handheld) | 手に持って記録したdatasetを学習用に変換する |
| [`setup`](#setup) | どの機器がどのnodeかを特定して設定に書く（PiPER，Pika） |
| [`probe`](#probe) | busや機器を読むだけで調べる |
| [`calibrate-joints`](#calibrate-joints) | URDF零姿勢の実測countを保存する |
| [`measure-travel`](#measure-travel) | 手で動かした可動域を保存する |
| [`identify-gravity`](#identify-gravity) | 重力modelを同定する |
| [`capture-pose`](#capture-pose) | followerの今の姿勢を保存する |
| [`commission`](#commission) | EEPROMを設定に合わせる |
| [`watchdog-test`](#watchdog-test) | 卓上試験：Bus Watchdog |
| [`check-hold`](#check-hold) | 卓上試験：指令が止まったfollowerが姿勢を保つか |
| [`tune-gravity`](#tune-gravity) | 重力補償を対話調整する |
| [`gravity-check`](#gravity-check) | 補償の有無による姿勢の変化を測る |

`calibrate-joints`，`measure-travel`，`identify-gravity`，`commission`，`watchdog-test`，`tune-gravity`，`gravity-check` はDynamixelの機体専用です（`probe` はDynamixel，PiPER，Pika Gripper，Pika Senseを読めます）．Dynamixelでないnodeを指定すると，理由を示して拒否します．`commission`，`watchdog-test`，`check-hold`，`gravity-check` はmockの設定を拒否します．

同じbusは，同時に1つのprocessしか開けません．dataflowが使っているbusを `probe` や `tune-gravity` で開くと（逆も同じ），あとから開いた方が `... is in use by another process` で止まります．

## roboloom launch { #launch }

launcherを開き，操作（`run`・`record`・`infer`）とoptionを選んでから起動します（[launcher](#launcher)）．

```text
roboloom [robot] [--set PATH=VALUE ...] [COMMON_OPTIONS]
roboloom launch [robot] [--set PATH=VALUE ...] [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath | 唯一の機体 | 指定するとrobotの一覧を出さずに次の画面を開く |
| 共通のoption | — | — | [共通のoption](#common-options)．launcherの初期値になる |
| `--set PATH=VALUE` | 文字列，複数回可 | — | nodeの値を1つ変える（[詳細](#set)） <span class="status status--mock">模擬のみ</span> |

launcherの初期値：<span class="status status--mock">模擬のみ</span>

| 指定 | 初期値 |
| --- | --- |
| なし | 前回の起動で選んだ内容．なければ設定の既定 |
| `--with`・`--without` | 設定の既定のoptionにこの変更を加えたもの．前回のoption・sensor・観測の選択は使わない．前回が `infer` で，このoptionに `policy` が入らないときは，操作を `run` にする |
| `--experiment` | 実験fileのoption（決め方は上と同じ）と，fileに書かれた task・長さ・回数・home・保存確認・動画の codec．書かれていないものは前回のまま．操作は，optionで `policy` が有効になれば `infer`，ならずに `seconds` があれば `record`．`infer` は `policy` を自動で有効にするので，`infer` 用のfileは `policy` を省ける．`steps` があるか，`policy` を有効にしたときだけあるnodeを `nodes` に書いたfileでは，`--without policy` か `policy` と競合するoptionを付けない限り，`policy` を有効にして `infer` で開く．fileに robot があれば，robotの一覧を出さない．選んだ内容は次回の初期値に残さない |
| `--sensors`・`--observe`・`--video-codec`・`--mock` | 上の内容に，この指定を重ねる |
| `--set` | 選択は変わらない．ただし `observe` か `recorder.video_codec` の値は，前回の観測か動画の codec の選択を置き換える．変えた値を要約に表示し，起動するときに使う |

```bash
uv run roboloom                                   # launcher
uv run roboloom --experiment drawer               # 実験fileの値を入れたlauncher
```

## roboloom init { #init }

機体設定（`.roboloom/<robot>/`）を，templateから生成します（同梱のtemplateは `rakuda2` と `piper-pika`）．

```text
roboloom init <robot> [--root DIR] [--template PACKAGE_OR_DIR] [--update]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | str | 必須 | 機体名．projectの名前にもなる |
| `--root DIR` | path | `.roboloom` | 生成先の親directory |
| `--template PACKAGE_OR_DIR` | packageかpath | 同梱のtemplate | roboloomに入っていないtemplateから作る：`template/` を持つpackage（`my_lab.robots.arm`）かdirectory（[自分のpackageから足す](../contribution/index.md#own-types)） |
| `--update` | flag | 切 | 既存のprojectを今の版のtemplateに追いつかせる：ないfileを足し，コピーしたままのfileを置き換え，編集済み・測定済みのfileは変えずに，templateだけにあるkeyとoptionを一覧にする |

```bash
uv run roboloom init rakuda2
```

## roboloom skills { #skills }

coding agent向けのskill（Agent Skill）を自分のprojectの `.agents/skills/` と `.claude/skills/` にコピーする（`install`）・コピーが今の版と合っているか確かめる（`check`．合わなければ終了code 1）・同梱の場所を表示する（`path`）．deviceは開きません（[Installation](../get-started/installation.md) の「coding agentで使う」）．

```text
roboloom skills install|check|path [--agent all|agents|claude] [--root DIR] [--force]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `action` | `install`，`check`，`path` | 必須 | 行う操作 |
| `--agent` | `all`，`agents`，`claude` | `all` | どのagentのskillのdirectoryか（`agents`：`.agents/skills`，`claude`：`.claude/skills`） |
| `--root DIR` | path | `.` | projectの根 |
| `--force` | flag | 切 | 内容の違うコピーを置き換える |

```bash
uv run roboloom skills install
```

## roboloom validate { #validate }

deviceを開かず，設定とdataflowを検証します．有効なoption，dataset名，動画の codec を表示します．

| 調べるもの | 調べ方 |
| --- | --- |
| 設定とdataflow | 選んだoptionか実験で，起動するときと同じように読み込む．それらで使わないnodeは調べない |
| 方策と各hook（[episodeのhook](configuration/hooks.md) も）の `factory` | 別のprocessで，方策のnodeと同じ場所からimportし，呼び出せるものかを調べる．`backend: server` では方策の `factory` を除く（serverの環境にあればよい） |

factoryは呼び出しません．`kwargs` の誤りやcheckpointがないことは，方策のnodeが読み込むときに分かります．importするとmoduleのtop levelのcodeが動き，PyTorchなどを読み込むと数秒かかります．実機が動いている間は `validate` を実行しません．

```text
roboloom validate [robot] [--set PATH=VALUE ...] [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath | 唯一の機体 | 検証する設定 |
| 共通のoption | — | — | [共通のoption](#common-options)（`--experiment` も受ける） |
| `--set PATH=VALUE` | 文字列，複数回可 | — | nodeの値を1つ変える（[詳細](#set)） <span class="status status--mock">模擬のみ</span> |

```bash
uv run roboloom validate --with digit
```

## roboloom run { #run }

dataflowを起動し，操作画面で続けて収集します（[runの操作](#run-operations)）．

```text
roboloom run [robot] [--plain] [--set PATH=VALUE ...] [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath | 唯一の機体 | 起動する設定 |
| `--plain` | flag | 切 | 行入力を使い，launcherを省く．`start <task>` は開始結果を待ち，標準出力に `recording '<task>'` または `error: <message>` を表示する．`start` を全nodeに送信した後でrecorderが拒否した場合は，Sessionが `stop` を送信する．`load_policy` も，読み込みが終わるか断られるまで次の行を受け付けず，読み込んだ方策または `error: <message>` を表示する．その間も Ctrl-C は ESTOP として働く．終了時の動作は上の表を参照．<span class="status status--mock">模擬のみ</span> |
| 共通のoption | — | — | [共通のoption](#common-options) |
| `--set PATH=VALUE` | 文字列，複数回可 | — | nodeの値を1つ変える（[詳細](#set)） <span class="status status--mock">模擬のみ</span> |

```bash
uv run roboloom run --with gravity                # launcherを開かずに起動
uv run roboloom run --mock                        # mock device
```

## roboloom record { #record }

一定時間のepisodeを収集して終わります．準備ができたら毎回Startを選びます（[操作画面](operator-screen.md#operations)）．

<span class="status status--mock">模擬のみ</span> [background保存](../data/recording.md#background-saving) では，`--plain` は最後のepisodeの後に保存待ちの処理が終わるまで待ち，保存結果を表示します．操作画面は結果が届くたびにlogに出し，終了を確定してから保存待ちの処理を待ちます．

```text
roboloom record [robot] --task TEXT --seconds N [--episodes N] [--home [NAME]] [--confirm] [--plain] [--set PATH=VALUE ...] [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath | 唯一の機体 | 起動する設定 |
| `--task TEXT` | str | 必須（実験fileの `task:` でも可） | 各frameに保存する task |
| `--seconds N` | float | 必須（実験fileの `seconds:` でも可） | 1 episodeの長さ（秒） |
| `--episodes N` | int | 1 | episodeの数 |
| `--home [NAME]` | flag または姿勢名 | 切 | episode ごとに controller の既定姿勢または指定した姿勢へ動かす．操作画面では [Move home](operator-screen.md#move-home) で初回の移動を確定または省略する．plain mode で stdin が TTY なら，準備ができてから姿勢を表示し，取得できた場合は推定値（最大移動の関節・移動量・推定時間）も表示する．Enter で移動し，`skip` で現在の姿勢から始める．以降の移動は自動で行う <span class="status status--mock">Mock only</span> |
| `--confirm` | flag | 切 | episodeごとに保存するか破棄するかを確認する．plain modeでは標準入力にTTYが必要．promptでは `save`・`save success`・`save failure`・`discard` を入力する（`s`・`d` も可）．`save failure cause=slip` のように [項目](../policy/evaluation.md#fields) も付けられる．promptは，実験の `field_choices` の値を表示する．破棄すると同じepisode番号でやり直す．EOF は episode を破棄して session を閉じる．Ctrl-C は先に ESTOP を送り，episode を破棄して follower を保持したまま終了する． <span class="status status--mock">Mock only</span> |
| `--plain` | flag | 切 | 操作画面を開かず，episodeを自動で開始する |
| 共通のoption | — | — | [共通のoption](#common-options) |
| `--set PATH=VALUE` | 文字列，複数回可 | — | nodeの値を1つ変える（[詳細](#set)） <span class="status status--mock">模擬のみ</span> |

実験fileが `steps:` を与えるときは，`--seconds` を指定します（`steps` は方策の手数なので `record` では使えません）．

```bash
uv run roboloom record --task "pick up the cup" --seconds 30 --home
```

## roboloom infer { #infer }

方策でepisodeを走らせます．option `policy` を自動で有効にします．保存には `--task` または実験fileの `task:` が必要です（[方策で動かす](../policy/run.md)）．

```text
roboloom infer [robot] (--seconds N | --steps N) [--episodes N] [--home [NAME]] [--confirm] [--policy MODULE:CALLABLE] [--policy-kwargs JSON] [--task TEXT] [--plain] [--set PATH=VALUE ...] [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath | 唯一の機体 | 起動する設定 |
| `--seconds N` | float | `--steps` かどちらか必須（実験fileでも可） | 1 episodeの長さ（秒） |
| `--steps N` | int | — | 現在のepisode内で方策が指定の手数を実行すると，そのepisodeを終える（1以上．`--seconds` とは同時に使えない）．<span class="status status--mock">Mock only</span> |
| `--episodes N` | int | 1 | episodeの数 |
| `--home [NAME]` | flag または姿勢名 | 切 | episode ごとに方策の既定姿勢または指定した姿勢へ動かす（[方策の home](../policy/run.md#home)）．TTY では [`record --home`](#record) と同じ確認を初回の移動前に行う <span class="status status--mock">Mock only</span> |
| `--policy MODULE:CALLABLE` | str | YAML の `factory` | 方策を返す関数 |
| `--policy-kwargs JSON` | JSON object | YAML の `kwargs` | factoryの引数全体を置き換える．引数を渡さない場合は `{}` を指定する．<span class="status status--mock">Mock only</span> |
| `--task TEXT` | str | — | 方策に渡す task．指定すると実行を保存する．指定しないと，起動時に `episodes are not saved: give --task (or task: in the experiment) to keep them` と表示する <span class="status status--mock">模擬のみ</span> |
| `--confirm` | flag | 切 | [`record --confirm`](#record) と同じ確認を行う．`--task` または実験fileの `task:` が必要 <span class="status status--mock">模擬のみ</span> |
| `--plain` | flag | 切 | 操作画面を開かず，episodeを自動で開始する．起動時にfactoryまたはserverのaddressと，上書きしたkwargsを表示する．<span class="status status--mock">Mock only</span> |
| 共通のoption | — | — | [共通のoption](#common-options) |
| `--set PATH=VALUE` | 文字列，複数回可 | — | nodeの値を1つ変える（[詳細](#set)） <span class="status status--mock">模擬のみ</span> |

| episodeの失敗 | 動作 |
| --- | --- |
| 方策が途中で停止するか，recorderが開始を受け付けた後に方策が開始を拒否した | episodeを失敗として破棄する．操作画面は理由を表示し，同じepisode番号で再試行できる．`--plain` はerrorを表示して終了する．<span class="status status--mock">Mock only</span> |

```bash
uv run roboloom infer --seconds 20 --policy my_lab.policies:load
uv run roboloom infer --experiment drawer         # configs/roboloom/drawer.yaml
```

## roboloom session { #session }

起動済みの `run` へ操作を1つ送ります．

```text
roboloom session [robot] <operation> [argument]
roboloom session [robot] home [NAME]
roboloom session [robot] load_policy [factory=<module:callable>] [kwargs.<key>=<value> ...]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath | 唯一の機体 | 操作を送る `run` の設定（optionは問わない） |
| `operation` | 下記のどれか | 必須 | `start`，`stop`，`save`，`discard`，`home`，`estop`，`release`，`quit`．方策の controller があれば `load_policy` も．方策に `teleop:` があれば `teleop`・`policy`・`stop_teleop` も（[teleopと介入](../policy/intervention.md#teleop)）．すべてのcontrollerが操作者の入力に従う構成では，[episodeの外でのteleop](../controllers/index.md#teleop) に `teleop`・`stop_teleop` を使えます．記録はありません．<span class="status status--mock">Mock only</span> |
| `argument` | str | — | `start` の task，`save` の成否（`success` または `failure`．[項目](../policy/evaluation.md#fields) は `'failure cause=slip'` のように同じ引用符の中に書く），`home` の姿勢名．`NAME` を省くと各 controller の既定姿勢を使う |
| `KEY=VALUE` | 文字列，複数可 | — | `load_policy` だけで使う．`kwargs.<key>=<value>` は今の方策の kwargs を1つ変え，`factory=<module:callable>` は別の方策を指す．読み込みの終わりと断った理由は，操作画面と plain の出力に出る（[値の書き方と条件](../policy/run.md#load-policy)） <span class="status status--mock">Mock only</span> |

```bash
uv run roboloom session home
uv run roboloom session home ready
uv run roboloom session save success
uv run roboloom session load_policy kwargs.checkpoint=$PWD/outputs/act/last
```

## roboloom serve-policy { #serve-policy }

<span class="status status--mock">模擬のみ</span>

この環境の方策を，`backend: server` の方策nodeへ提供します（[別のprocess](../policy/remote.md#running-the-policy-in-another-process)）．robotの設定は読みません．

```text
roboloom serve-policy (<module:callable> | --from POLICY_YAML | --experiment EXPERIMENT_YAML) [--kwargs JSON] [--address HOST:PORT] [--authkey-env NAME]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `policy` | `module:callable` | — | 方策を返す関数（`--from`・`--experiment` とどれか1つ） |
| `--from POLICY_YAML` | path | — | この方策nodeのfile（例：`.roboloom/<robot>/nodes/policy.yaml`）の `factory`，`kwargs`，`server.address` を使う |
| `--experiment EXPERIMENT_YAML` | path | — | この実験file（例：`configs/roboloom/<name>.yaml`）が方策に与える `factory`，`kwargs`，`server.address` を使う |
| `--kwargs JSON` | JSON | fileの `kwargs` | 関数の引数（fileのものを置き換える） |
| `--address HOST:PORT` | str | fileの `server.address`，なければ `127.0.0.1:18765` | 待ち受けるaddress |
| `--authkey-env NAME` | str | fileの `server.authkey_env`，なければ `ROBOLOOM_POLICY_AUTHKEY` | 秘密の文字列を読む環境変数 |

```bash
uv run roboloom serve-policy --from .roboloom/rakuda2/nodes/policy.yaml
```

## roboloom check-policy { #check-policy }

<span class="status status--mock">模擬のみ</span>

記録したepisodeを，方策のcontrollerを通して方策とhookに渡し，その指令を記録した行動と比べます．open loopです（[記録したepisodeで方策を確かめる](../policy/evaluation.md#check-policy)）．deviceは開きません．設定でまだ埋めていない値には，常に模擬の値を使います．option `policy` を自動で有効にします．方策かhookの失敗で途中で終わると，終了code 1です．

```text
roboloom check-policy [robot] --dataset DIR --episode N [--policy MODULE:CALLABLE] [--policy-kwargs JSON] [--out DIR] [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath | 唯一の機体 | 方策のcontrollerのある設定 |
| `--dataset DIR` | path | 必須 | 記録したdataset |
| `--episode N` | int | 必須 | datasetの中のepisode番号 |
| `--policy MODULE:CALLABLE` | str | YAMLの `factory` | 方策を返す関数 |
| `--policy-kwargs JSON` | JSON object | YAMLの `kwargs` | [`infer`](#infer) と同じく，factoryの引数全体を置き換える |
| `--out DIR` | path | — | ここに `rows.parquet` を書く（前のfileは置き換える）．指定しなければ要約だけを表示する |
| 共通のoption | — | — | [共通のoption](#common-options)（`--experiment` は機体，option，方策を決める．`--mock` を付けても変わらない） |

| `rows.parquet` の列 | 型 | 値（1つの行動につき1行） |
| --- | --- | --- |
| `row` | int | 観測した記録の行 |
| `t_s` | float | episodeの開始からの秒数 |
| `chunk` | int | 何回目の推論のchunkの行動か |
| `infer_ms` | float | 推論にかかった時間．並んでいた行動ならnull |
| `policy` | floatのlist | 方策が返した値（`hold` の関節では，返したままのNaNもある） |
| `filtered` | floatのlist | `hold` とhookの後の値 |
| `command` | floatのlist | 行動の周期の終わりの指令．補間と `max_speed` の後の値 |
| `recorded` | floatのlist | この行のdatasetの `action` |
| `changed` | bool | hookが行動を変えた |
| `intervention` | bool | datasetの `action.intervention`．記録していなければnull |

vectorの並びはdatasetの `action` と同じです．fileのmetadataに，`names` と `units` がJSONで入ります．観測が古いか，まだ届いていない間は行動を取らず，行もありません．その長さは要約に出ます．

```bash
uv run roboloom check-policy --experiment cup --dataset .roboloom/rakuda2/datasets/rakuda2 --episode 3
uv run roboloom check-policy rakuda2 --dataset /data/cup --episode 0 --policy my_policy:load --out outputs/check
```

## roboloom check-dataset { #check-dataset }

記録したdatasetを読むだけで検査します：episode数とfileの整合，動画の長さと行数，`valid` が0の行の割合，成否の数，[途中で終わった回](../data/recording.md#aborted-runs) の数．問題があれば終了code 1です（[dataの検査](../data/check-and-train.md)）．

<span class="status status--mock">模擬のみ</span> `episode spool:` の通知に，保存待ちと未確定の [spool内のepisode](../data/recording.md#background-saving) の数が出ます．

```text
roboloom check-dataset [robot | DATASET_DIR] [--recover] [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath，またはdatasetのdirectory | 唯一の機体のdataset | 検査するdataset．optionで名前が変わるdatasetは `--with` で選ぶ |
| `--recover` | flag | 切 | 途中で止まったdatasetへの書き込みを戻してから検査する（[保存したepisode](../data/recording.md#saved-episodes)） |
| 共通のoption | — | — | [共通のoption](#common-options)（dataset名を決める `--with`・`--without`・`--experiment`） |

```bash
uv run roboloom check-dataset --with digit
```

## roboloom delete-episodes { #delete-episodes }

<span class="status status--mock">模擬のみ</span> 一部のepisodeを除いたdatasetを作ります．残したepisodeの成否，メモ，項目，方策の記録は，新しい番号で残ります（[episodeを消す](../data/check-and-train.md#delete-episodes)）．元のdatasetは変えません．新しいdatasetは `check-dataset` と同じように検査し，問題があれば何も残しません．

```text
roboloom delete-episodes [robot | DATASET_DIR] <episode> [<episode> ...] --output DIR [--reason TEXT] [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath，またはdatasetのdirectory | 唯一の機体のdataset | 元のdataset．optionで名前が変わるdatasetは `--with` で選ぶ |
| `episode` | int | 必須 | 除くepisodeの番号 |
| `--output DIR` | path | 必須 | 新しいdatasetのdirectory．すでにあれば拒否する |
| `--reason TEXT` | str | — | 新しいdatasetの `meta/roboloom.json` に残す理由 |
| 共通のoption | — | — | [共通のoption](#common-options)（dataset名を決める `--with`・`--without`・`--experiment`） |

記録中か保存待ちのepisodeがあるdatasetと，`problems` のあるdatasetは拒否します．ただし，除くepisodeの動画の長さが合わないだけなら受け付けます．すべてのepisodeを除くこともできません．いちばん新しいepisodeの記録を書く前にrecorderのprocessが強制終了していた場合も拒否し，成否，メモ，項目が残っているfileを示します．そのdatasetに次の記録をする前に，[`label`](#label) でepisodeに付け直してください．残すepisodeが10を超え，1行だけのepisodeとそれより長いepisodeが混ざっていると，LeRobotが書き込めないことがあります．そのときは，あわせて除くべき1行だけのepisodeの番号を示します．

```bash
uv run roboloom delete-episodes --with digit 2 5 --output datasets/clean --reason "dropped the cup"
```

## roboloom label { #label }

保存済みのepisodeに，評価の成否，メモ，[項目](../policy/evaluation.md#fields) を付ける・付け直します．指定しなかったものはそのまま残ります．datasetの `meta/roboloom_episodes.jsonl` に追記し，成否の数を表示します（[episodeごとの記録](../data/recording.md#episode-records)）．

```text
roboloom label [robot | DATASET_DIR] <episode | last> [success|failure] [--note TEXT] [--field NAME=VALUE ...] [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath，またはdatasetのdirectory | 唯一の機体のdataset | 対象のdataset．optionで名前が変わるdatasetは `--with` で選ぶ |
| `episode` | intか `last` | 必須 | datasetでのepisode番号．`last` はいちばん新しい保存済みのepisodeで，そのtaskと保存した時刻を表示する．記録中のepisodeと，停止したまま保存も破棄もしていないepisodeは数えない．`save` が受け付けたepisodeの書き込みが終わるまでは拒否する <span class="status status--mock">模擬のみ</span> |
| `verdict` | `success`，`failure` | — | 成否．`--note` も `--field` もなければ必須 |
| `--note TEXT` | str | — | 成否と一緒に残すメモ |
| `--field NAME=VALUE` | str | — | episodeに残す名前と値．繰り返して指定できる．`NAME=` はその項目を消す <span class="status status--mock">模擬のみ</span> |
| 共通のoption | — | — | [共通のoption](#common-options)（dataset名を決める `--with`・`--without`・`--experiment`） |

```bash
uv run roboloom label --with policy 3 failure     # 評価のdatasetのepisode 3
uv run roboloom label --with policy last failure  # いちばん新しいepisode
uv run roboloom label --with policy 3 --field object=cup --field cause=slip
```

## roboloom results { #results }

<span class="status status--mock">模擬のみ</span> 評価の成績を表示します：すべてのepisodeと [途中で終わった回](../data/recording.md#aborted-runs) の表，続いてtask・方策・[項目](../policy/evaluation.md#fields) ごとの成功数．datasetのmetadataだけを読みます．表示の見方は [成績を数える](../policy/evaluation.md#results) にあります．

```text
roboloom results [robot | DATASET_DIR] [--by NAME ...] [--csv PATH] [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath，またはdatasetのdirectory | 唯一の機体のdataset | 対象のdataset．optionで名前が変わるdatasetは `--with` で選ぶ |
| `--by NAME ...` | `task`，`policy`，または項目の名前 | task，方策，すべての項目 | 何ごとに数えるか．`fields.NAME` は必ず項目を指す（名前が `task`・`policy` の項目も選べる）．どの回にもない項目はerrorになる |
| `--csv PATH` | path | — | 1回1行の表をこのfileにも書く（既にあれば置き換える） |
| 共通のoption | — | — | [共通のoption](#common-options)（dataset名を決める `--with`・`--without`・`--experiment`） |

| CSVの列 | 内容 |
| --- | --- |
| `episode` | episode番号．途中で終わった回では空 |
| `result` | `success`，`failure`，`unlabelled`，`aborted` |
| `ended` | 途中で終わった理由（`estop`，`fault` など） |
| `saved` | 保存した時刻，または途中で終わった時刻 |
| `task`，`frames` | task と行数 |
| `policy`，`policy_kwargs` | factoryと引数（JSON）．方策serverでは `server <address>` と，方策が `describe` で返した内容．記録がなければ `unknown`，方策を使っていなければ空 |
| `note` | メモ．途中で終わった回では，その理由 |
| `fields.<name>` | 項目ごとに1列 |

```bash
uv run roboloom results --with policy --by policy --csv results.csv
```

## roboloom convert-handheld { #convert-handheld }

<span class="status status--dev">開発中</span>

followerのない構成で手に持って記録したdatasetを，相対の姿勢の行動を持つ学習用のdatasetに変換します（[手に持って収集する](../tutorials/pika-handheld.md)）．

```text
roboloom convert-handheld [robot] [--action delta|relative-chunk] [--horizon N] [--hands A,B] [--max-gap N] [--output DIR] [--repo-id ID]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath | 唯一の機体 | 記録した設定（そのdatasetを読む） |
| `--action` | `delta`，`relative-chunk` | `delta` | `delta`：1手 `inv(P[t]) P[t+1]`．`relative-chunk`：`inv(P[t]) P[t+k]`（k=1..horizon）を1行に並べる（chunk_size 1 で学習する） |
| `--horizon N` | int | 16 | `relative-chunk` の手数 |
| `--hands A,B` | 名前のリスト | すべての姿勢 | 変換する姿勢の入力 |
| `--max-gap N` | int | 3 | 追跡が切れた行を，1つの切れ目につき何行まで埋めるか |
| `--output DIR` | path | 記録の `<output>-<action>` | 変換先 |
| `--repo-id ID` | str | `<repo_id>-<action>` | 変換先の repo id |

```bash
uv run roboloom convert-handheld --action relative-chunk --horizon 16
```

## roboloom setup { #setup }

<span class="status status--dev">開発中</span> どのCAN interface・serial port・trackerが，設定のどのPiPER・Pika Gripper・Pika Senseかを特定し，nodeのfileに書きます．機器は読むだけで，有効化・移動・零点の書き込みはしません．手順は [PiPER＋Pika：機体設定](../tutorials/piper-pika/setup.md) にあります．

```text
roboloom setup [robot] [--step check,can,arms,senses,trackers,grippers,validate]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | str | `.roboloom/` に1台だけならそれ | 機体設定 |
| `--step A,B` | 段階のリスト | すべて（この順） | 実行する段階 |

- 腕は指定された腕のjoint1を手で回し，Senseは開閉し，trackerはSenseを動かし，Gripperは USB を抜き差しして特定します．変化したものがちょうど1つのときだけ決めます．
- 設定済みの値は先に表示し，Enterでそのまま使い，`r` で特定し直します．
- CAN interfaceが有効でないときは，実行する `sudo ip link ...` を表示します（実行はしない）．
- motorが有効なPiPERがあると止まります（無効にすると落ちるので，setupは無効にしない）．

```bash
uv run roboloom setup piper-pika
uv run roboloom setup piper-pika --step grippers
```

## roboloom probe { #probe }

Dynamixelのbusを読むだけで調べます：ID・model・registerと読み出し時間（目安の周期上限）．`can0` のようなCAN interface（`/` を含まない名前）を渡すと，PiPER（[開発中](../robots/piper/index.md)）のfirmware・関節角・状態・有効化・温度・異常を読みます（有効化も移動もしない）．`--device pika` では，serial portのPika Gripper（[開発中](../robots/pika/index.md)）の版・角度・状態のbit・温度・feedbackの周期を，`--device pika_sense` では，Pika Sense（[開発中](../controllers/pose-ik.md)）のserialの版・挟みの角度・`Command`・feedbackの周期を読みます．

```text
roboloom probe <port> [--device dynamixel|pika|pika_sense] [--ids 1,2,3] [--baudrate N]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `port` | str | 必須 | serial port（Dynamixel，Pika）かCAN interface（PiPER） |
| `--device` | `dynamixel`，`pika`，`pika_sense` | `dynamixel` | serial portの先の機器（CAN interfaceならPiPER） |
| `--ids 1,2,3` | 整数のリスト | broadcastで見つけたID | 読むDynamixelのID |
| `--baudrate N` | int | 1000000 | baud rate |

```bash
uv run roboloom probe /dev/ttyUSB0
```

## roboloom calibrate-joints { #calibrate-joints }

URDF零姿勢の実測countをcalibrationに保存します．busには書き込みませんが，local YAMLを保存します．腕のtorqueが切れていることが必要です．

```text
roboloom calibrate-joints <calibration> [--joints A,B]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `calibration` | path | 必須 | calibrationのYAML |
| `--joints A,B` | 名前のリスト | すべての関節 | 記録する関節 |

```bash
uv run roboloom calibrate-joints .roboloom/rakuda2/calibration/leader_right.yaml
```

## roboloom measure-travel { #measure-travel }

手で動かした可動域を保存します．busには書き込みませんが，local YAMLを保存します．腕のtorqueが切れていることが必要です．

```text
roboloom measure-travel <calibration> --out PATH
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `calibration` | path | 必須 | calibrationのYAML |
| `--out PATH` | path | 必須 | 可動域を保存するfile |

```bash
uv run roboloom measure-travel .roboloom/rakuda2/calibration/leader_right.yaml --out .roboloom/rakuda2/calibration/travel_right.yaml
```

## roboloom identify-gravity { #identify-gravity }

保持電流を測定して重力modelを同定します（leaderの重力補償，followerの `model_residual` 推定器）．`--collect` はmotorに通電するので，通電前に操作者へ確認します．

```text
roboloom identify-gravity <calibration> --out PATH [--collect] [--data NPZ] [--delta N] [--max-rms-mA X]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `calibration` | path | 必須 | calibrationのYAML |
| `--out PATH` | path | 必須 | 重力modelを保存するfile |
| `--collect` | flag | 切 | 先に新しい姿勢を集める（腕に通電する） |
| `--data NPZ` | path | `--out` の隣 | 保持電流のnpz |
| `--delta N` | int | 30 | 近づくときのずらし（count） |
| `--max-rms-mA X` | float | 15.0 | 当てはめの残差のRMSの上限（mA）．超えるとmodelを保存しない |

```bash
uv run roboloom identify-gravity .roboloom/rakuda2/calibration/leader_right.yaml --out .roboloom/rakuda2/calibration/gravity_right.yaml --collect
```

## roboloom capture-pose { #capture-pose }

followerの今の姿勢を `poses/<follower>/<name>.yaml` に保存します（動かしません）．home に使います．

```text
roboloom capture-pose [robot] [follower] <name> [--force] [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath | 唯一の機体 | 設定 |
| `follower` | str | 唯一のfollower | 姿勢を読むfollower（followerが1台なら省略可） |
| `name` | str | 必須 | 姿勢の名前 |
| `--force` | flag | 切 | 同じ名前の姿勢を上書きする |
| 共通のoption | — | — | [共通のoption](#common-options) |

```bash
uv run roboloom capture-pose ready
```

## roboloom commission { #commission }

nodeのEEPROM（Operating Mode，Current Limit）を読んで設定と比べ，差分と操作者の確認を経て書き込み，読み戻します．

```text
roboloom commission [robot] <node> [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath | 唯一の機体 | 設定 |
| `node` | str | 必須 | Dynamixelのnode |
| 共通のoption | — | — | [共通のoption](#common-options)（optionで期待する値が変わる） |

```bash
uv run roboloom commission leader --with gravity
```

## roboloom watchdog-test { #watchdog-test }

卓上試験：Bus Watchdogが電流modeのmotorを止めるかを確かめます（通電する）．nodeに `bus_watchdog_ms` が必要です．

```text
roboloom watchdog-test [robot] <node> <joint> [--current-mA X] [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath | 唯一の機体 | 設定 |
| `node` | str | 必須 | Dynamixelのnode |
| `joint` | str | 必須 | 押す関節 |
| `--current-mA X` | float | 30.0 | 押す電流（mA） |
| 共通のoption | — | — | [共通のoption](#common-options) |

```bash
uv run roboloom watchdog-test leader r_arm_sh_pitch1 --with gravity
```

## roboloom check-hold { #check-hold }

卓上試験：指令が来なくなったfollowerが姿勢を保つかを測り，確認後にYAMLへ `unattended:` を書きます（通電する）．`unattended` を `unknown` と宣言する機種だけが対象です（[脱力したときと放置したときの性質](configuration/followers.md#torque-off-and-unattended)）．

```text
roboloom check-hold [robot] <follower> --tolerance X [--seconds N] [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath | 唯一の機体 | 設定 |
| `follower` | str | 必須 | 試すfollower |
| `--tolerance X` | float | 必須 | 保持とみなす最大の変化（followerの単位） |
| `--seconds N` | float | 10.0 | 指令を止めて見ている時間（秒） |
| 共通のoption | — | — | [共通のoption](#common-options) |

```bash
uv run roboloom check-hold left --tolerance 0.02                 # PiPER の left
```

## roboloom tune-gravity { #tune-gravity }

leaderの重力補償のgainとholdを，関節ごとに対話調整します（腕に通電する）．deviceを開く前にTTYを要求します．同じbusを開くdataflowは先に止めます．keyは [重力調整](operator-screen.md#gravity-tuning) を参照してください．

```text
roboloom tune-gravity [robot] <node> <group> [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath | 唯一の機体 | 設定 |
| `node` | str | 必須 | Dynamixelのleader node |
| `group` | str | 必須 | `gravity_comp` のgroup（例：`right_arm`） |
| 共通のoption | — | — | [共通のoption](#common-options)（`--with gravity` で重力補償の設定を選ぶ） |

```bash
uv run roboloom tune-gravity leader right_arm --with gravity
```

## roboloom gravity-check { #gravity-check }

同じ姿勢で，設定のgainの倍率ごとに腕を放し，補償の有無による姿勢の変化を測ります（腕に通電する）．

```text
roboloom gravity-check [robot] <node> <group> [--poses N] [--scales 1,0] [COMMON_OPTIONS]
```

| option | 型 | 既定値 | 説明 |
| --- | --- | --- | --- |
| `robot` | 機体名かpath | 唯一の機体 | 設定 |
| `node` | str | 必須 | Dynamixelのleader node |
| `group` | str | 必須 | 制御のgroup（例：`right_arm`） |
| `--poses N` | int | 3 | 試す姿勢の数 |
| `--scales 1,0` | 数のリスト | `1,0` | 各姿勢で試す，設定のgainの倍率（例：`1,0,2,-2`） |
| 共通のoption | — | — | [共通のoption](#common-options)（`--with gravity`） |

```bash
uv run roboloom gravity-check leader right_arm --with gravity
```
