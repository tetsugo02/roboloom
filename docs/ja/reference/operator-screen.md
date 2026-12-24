# Operator screen

| Detail | 説明 |
| --- | --- |
| — | 対話端末の `run`・`record`・`infer`・`tune-gravity` はTextualを使います．起動の前に操作と起動optionを選ぶlauncherと，起動したdataflowを操作する操作画面があります．操作画面では設定の編集やoptionの切り替えは行いません．optionはdataflowの実行中には切り替えません（制御modeが変わるためです）． |

## Launcher { #launcher }

| Detail | 説明 |
| --- | --- |
| — | `roboloom`（または `roboloom launch`）は必ずlauncherを開き，付けたoptionを[初期値](cli.md#launch)にします．`roboloom rakuda2` のようにrobotを指定した場合は一覧を出しません．`run`・`record`・`infer` も，対話端末では `--with`・`--without`・`--experiment`・`--plain` を指定しなければ先にlauncherを開き，commandの引数を初期値にします． |

### Screens { #launcher-screens }

launcher の検証・起動失敗時の復帰・姿勢選択 <span class="status status--mock">模擬のみ</span>

| 画面・欄 | 内容 |
| --- | --- |
| robotの一覧 | 左に `.roboloom/` の下で `config.yaml` を持つrobot（dataset名と既定で有効なoptionつき），右に選択中のrobotの設定（file，dataset名，各optionの説明・`requires`・競合・dataset名，既定で有効か）．前回のrobotにcursorがある |
| Operation | `run`・`record`・`infer` から選ぶ．`record` と `infer` では task・seconds・episodes を入力する．`infer` で task が空のときは，episode を保存しないことを入力欄の下に表示する <span class="status status--mock">模擬のみ</span> |
| Home controls | `Move home before every episode` にチェックを入れ，姿勢を選ぶか既定の姿勢を使う．選択した設定に `home:` がある場合に `record` と `infer` で表示する |
| Ask to save or discard after every episode | `record` と `infer` で，episodeごとの保存確認を有効にする．選択はlauncherに記憶される <span class="status status--mock">模擬のみ</span> |
| Options | 設定の `options:` を `help` の説明付きのカードで並べる（有効は緑，競合で外れるものは黄の線と理由）．チェックを入れると `requires` のoptionも有効になり，`conflicts` のoptionは外れる．外すと，それを必要とするoptionも外れる．競合するoptionのカードには，有効にすると外れるoptionの名前を文字で示す（`turning it on turns off: ...`）．`infer` に切り替えると，定義済みの `policy` option が有効になる．別の操作へ切り替えると，`infer` を選ぶ前の状態に戻る <span class="status status--mock">Mock only</span> |
| Devices | 「mock devices (no hardware)」でmock deviceを使う．「Video codec (storage: video)」で動画の codec（`YAML / dataset`・`AV1`・`H.264`）を選ぶ．`YAML / dataset` は recorder の YAML の指定（追記では保存済みの動画の codec，どちらもなければ H.264．[Video codec](configuration/recorder.md#video-codec)） |
| 要約 | 操作，`mock` か `HARDWARE` か（チェックを入れなくても YAML が `mode: mock` なら `mock (mode: mock in config.yaml)`），有効なoption，dataset名，動画の codec，置き換わるnode file（削除は `(removed)`）．`--experiment` では，その名前も出し，dataset名は実験fileのものになる．[`--set`](cli.md#set) では，変えた値を1行ずつ出す．`infer --steps` や実験fileで長さをstep数で指定した場合は，その行も出す．秒数を入力すると，そちらを使う <span class="status status--mock">模擬のみ</span>．方策controllerまたは `policy` optionがある場合は `Policy drives the robot when an episode starts` を表示し，factoryやserverのaddressを解決できる場合は同じ行に表示する．指定された `--policy` も反映する．<span class="status status--mock">Mock only</span> Launch の前に `load_config` で選択を検証する．無効な設定（例として `infer` が未知の node を観測する場合）は理由を表示し，Launch を無効にする |
| sensorと方策の観測 | sensor起動と方策の観測の独立したチェック欄．方策の観測の欄は，推論への切り替えなどで起動optionを変更すると，選択された policy YAML の既定値に更新される．観測を明示的に選択した後は，空の選択も含め，modeやoptionを変更しても保持する（[sensor選択](cli.md#sensor-selection)） |

| Detail | 説明 |
| --- | --- |
| — | 2つ目の画面は，左の操作panel（Operation・Devices），右のoption panel，下の要約panelに分かれます．幅が90桁未満の端末ではpanelを縦に並べます． |

### Keys { #launcher-keys }

| key・操作 | 動作 |
| --- | --- |
| Enter（robotの一覧） | 選んで次の画面へ進む |
| Esc（robotの一覧） | 何も起動せずに終了する |
| Launch（Ctrl-S） | 起動する．起動時に `RoboloomError` が出ると，同じ選択を保持し，error banner を表示して launcher に戻る |
| Cancel | 何も起動せずに終了する |
| Back（Esc） | robotの一覧から来た場合は一覧へ戻る．それ以外ではEscはCancelと同じ |
| 境界のdrag，focusして矢印key | panelの大きさを変える（操作画面と同じ） |
| 境界のdouble-click，Ctrl-R | panelの大きさを元に戻す |

### Saved choices { #launcher-files }

| file | 内容 |
| --- | --- |
| `.roboloom/logs/last_robot` | 選んだrobot．次回の一覧のcursorの位置 |
| `.roboloom/<robot>/logs/last_launch.yaml` | 操作・option・device・sensor と観測の選択・選んだ `home_pose`．次回の初期値．観測は，YAML の既定値を使うか，明示指定かを区別して残す．`--experiment` で開いたときの選択は残さない <span class="status status--mock">模擬のみ</span> |

## Layout { #layout }

状態 banner と操作ボタン <span class="status status--mock">模擬のみ</span>

| 領域 | 内容 |
| --- | --- |
| header と状態 banner | 3行で表示する．1行目は機体名と mode，赤い `[e] ESTOP` ボタン．2行目は状態と進捗で，`run` で記録中は経過時間・行数・保存済み episode 数・task を表示する．task のない `infer` には `NOT SAVED` が付く．3行目は該当する場合の `Driver: POLICY` または `Driver: LEADER` badge，警告，node の状態を表示する．`start` の準備状態は Operations に表示する |
| Status tab | node一覧と詳細．幅100文字以上では左右に並べ，それ未満ではDetailsで選択nodeの詳細を確認する |
| `teleop_sync` の方策の行 | `teleop: syncing leader` は許容差を外れた同期対象の関節の差を符号付きで表示する．`hold N s` は残りの保持時間（`sync_hold_s`）を示す．pickup 前に同期が timeout すると `teleop sync timed out` を表示する．[leader の同期](../policy/intervention.md#teleop-sync) <span class="status status--mock">Mock only</span> |
| `backend: server` の方策の行 | server がいない間は `disconnected` と server の address を表示する．つなぎ直したあとは，次の `start` まで `policy server connected again: <describe()>` を表示する．[server の起動し直し](../policy/remote.md#restart) <span class="status status--mock">Mock only</span> |
| `teleop_sync` の leader の行 | 該当する場合，home 状態に `holding` または `releasing` が出る．`sync rejected` は要求を拒否した理由を表示する．`trigger_rest` は上書き中の rest を leader の関節ごとに表示する．<span class="status status--mock">Mock only</span> |
| recorderの行 | recorderの状態を表示し，保存待ちがあれば保存中の1件を含めて `saving N queued` を表示する．Detailsには `pending_saves` と `max_pending_saves` が出る．[background保存](../data/recording.md#background-saving) <span class="status status--mock">模擬のみ</span> |
| Details tab | 選択nodeの状態，項目，単位，更新からの時間．node選択は表示だけを変更し，操作はdataflow全体を対象にする |
| Logs tab | tabを選ぶまで隠す．独立してscrollでき，非表示中の新着も保持する．過去の行を読んでいる間は新着で位置を戻さない．画面は最大10,000行を保持し，doraの全logは設定の隣の `logs/` に残る |
| Operations | どの tab でも下部に残る．状態に応じて大型の操作ボタンを切り替える．状態遷移時は主ボタンに focus を移す（command 入力中や dialog 表示中を除く）．拒否時はボタンの上にすぐ理由を表示し，ボタンを点滅させる |
| 境界 | 一覧と詳細の間の縦の境界で左右の幅，上段とOperationsの間の横の境界で上下の高さを変える（Logsや80×24でも上下の調整ができる）．境界のdouble-clickで，その方向を既定サイズへ戻す．最小サイズを設け，paneと入力欄が操作できなくなるまで縮めることを防ぐ |

| Detail | 説明 |
| --- | --- |
| — | resizeしても選択tab・node・入力内容を保持します．幅・高さの比率はsession内で保持し，tab切り替えや端末のresize後も引き継ぎます．fileには保存しません． |

### Colors { #colors }

| 表示 | 色 |
| --- | --- |
| nodeの状態（一覧と詳細） | 正常は緑，注意は黄，異常は赤 |
| 2秒以上更新のないnode | 赤の `STALE` |
| 初期姿勢の名前（詳細） | magenta |
| 記録中のtask（詳細） | cyan |
| 制限・拒否・error（詳細） | 黄または赤 |
| headerの警告，未保存（`UNSAVED`） | 黄 |
| `HOLD`・`TELEOP`・`● REC` | 順に success・accent・error の色 |
| `STOPPED`・`HOMING` | warning の色 |
| home の詳細（`holding`・`releasing`） | warning の色 <span class="status status--mock">Mock only</span> |
| `ESTOP`・`FOLLOWER LATCHED` | `ESTOP` は赤地に白，`FAULT` と `RELEASED` は error の色．状態 banner に再起動が必要な状態を示す <span class="status status--mock">Mock only</span> |
| 使えない操作 | 薄く表示 |
| log | 記録や非常停止などの報告ごとの色を保つ |

## Keys { #keys }

| key | 動作 |
| --- | --- |
| ↑ / ↓ | 項目選択．入力欄では履歴 |
| Enter | 選択操作の実行，またはcommand送信 |
| Tab / Shift-Tab | 入力欄ではcommand名の補完候補を巡回．それ以外ではfocus移動 |
| Ctrl-N / Ctrl-P | pane間の移動．境界にもfocusできる |
| Ctrl-L | command欄へ移動 |
| Esc | 補完・確認をcancel．境界のdragを解除 |
| Ctrl-G | 確認なしで非常停止を要求（確認中・drag中も使える） |
| Ctrl-C | 直ちに ESTOP を送り，follower を保持して終了する．dialog や command 入力欄でも有効．`tune-gravity` では保存・破棄の dialog を開く． <span class="status status--mock">Mock only</span> |
| Ctrl-Q | 終了確認を開く |
| Ctrl-O | Logsを開いて末尾へ移動 |
| 矢印key（境界にfocus） | 対応方向のサイズ調整 |
| Ctrl-R / Home（境界にfocus） | その境界を既定へ戻す |

| Detail | 説明 |
| --- | --- |
| — | 入力欄・確認以外では，次の文字keyで操作を要求できます．入力中と dialog 中は文字 key の shortcut を抑制します（Move home と [項目](#field-choices) の dialog では，`e` は ESTOP）．Space と `e` のほかは [変更](#key-map) できます． |

| key | 操作 |
| --- | --- |
| Space | focus 中の操作ボタンを実行する．主操作は `HOLD`・`TELEOP` で開始，`● REC` で停止 |
| `e` | ESTOP |
| `q` | 終了 |
| `h` | 利用できる場合に [Move home](#move-home) を開く |
| `s` | 保存 |
| `y` / `n` | 停止した episode を `success` / `failure` として保存する．停止していないときは断る <span class="status status--mock">模擬のみ</span> |
| `d` | Discard の確認を開く <span class="status status--mock">Mock only</span> |
| `r` | 確認後に脱力する．`tune-gravity` では再開 |
| `t` | episode の外では `TELEOP: OFF ⇄ ON`，`teleop:` がある方策の episode 中は `DRIVER: POLICY ⇄ LEADER` を切り替える．ボタンは現在の状態を表示する．[episode の外での teleop](../controllers/index.md#teleop)，[方策への介入](../policy/intervention.md#teleop) <span class="status status--mock">模擬のみ</span> |
| `p` | `teleop:` がある方策の episode 中に，robot を方策へ戻す |

| 別名 | 同じ動作 |
| --- | --- |
| F2 | command欄へ移動 |
| F6 / Shift-F6 | pane移動 |
| F12 | 非常停止 |
| Ctrl-End | log末尾 |

| Detail | 説明 |
| --- | --- |
| — | 画面下の案内は主要なCtrl系の組み合わせを表示します． |

### Key map { #key-map }

<span class="status status--mock">模擬のみ</span>

[`nodes/session.yaml`](configuration/recorder.md#session) の `keys` で，操作に別の key を割り当てられます．keyboard として認識される foot pedal なら，それだけで使えます．ボタンには，その操作の最初の key が出ます．ボタンのない `finish_*` の key は，記録中にボタンの上の行に出ます．

```yaml
# nodes/session.yaml
type: terminal
keys:
  primary: f13            # one pedal: start and stop
  success: [y, f14]       # another: save as a success; `y` still does it
  finish_failure: f15     # a third: stop and save as a failure at once
```

| 操作 | 既定値 | 使える状態 | 要求 |
| --- | --- | --- | --- |
| `primary` | —（Space はいつも使える） | `HOLD`・`TELEOP`・complete・`● REC` | 開始．`● REC` では停止 |
| `success`・`failure` | `y`・`n` | `STOPPED` | `save success`・`save failure` |
| `finish_success`・`finish_failure` | — | `● REC` | `finish success`・`finish failure`．1回押すと episode を終えて保存する（[操作](#operations)） |
| `save` | `s` | `STOPPED` | 保存 |
| `discard`・`home`・`teleop`・`policy`・`release`・`quit` | `d`・`h`・`t`・`p`・`r`・`q` | すべて | 上の表と同じ．確認も同じ |

| 項目 | 規則 |
| --- | --- |
| 値 | key，または key のリスト．その操作の既定の key と置き換わる．`[]` なら key なしにする |
| key の名前 | 1文字（`y`，`"="`），`f1`，`f3`〜`f5`，`f7`〜`f11`，`f13`〜`f24`，`pageup`，`pagedown` |
| 変えられない key | `e`・Ctrl-G・F12（ESTOP），Space，Enter，Esc，Tab，矢印 key，Home，End，F2，F6 と，Ctrl・Shift との組み合わせは，操作に割り当てられない |
| 1つの key に2つの操作 | `primary: f13` と `success: [y, f13]` のように，同じ状態で使うことがなければ割り当てられる．それ以外は設定を断る．この2つを1つの key にすると，続けて2度押しただけで，成否を判断する前の episode を `success` として保存する．`--confirm` を付けた実行では，時間や step 数で終わるのとほぼ同時に停止を押したときも同じ．このような実行では，上の例のように key を分ける |
| 使える場所 | 文字 key は既定の key と同じ．それ以外の key は，command 欄に focus があるときも使える．dialog の中と `tune-gravity` では，割り当てた key は使えない |
| `run` | Start は task 入力欄を開くので，task の入力は残る |
| 押し続けた key | Space と同じく繰り返し入力になり，1回ごとに押したことになる．複数の操作を割り当てた pedal は短く踏むか，pedal の側で繰り返しを切る |
| 端末 | F13〜F24 は，desktop と端末がそのまま渡す必要がある．多くの端末では Shift-F1〜Shift-F12（Shift-F3 と Shift-F6 を除く）も F13〜F24 として扱うので，pedal がなくても割り当てを試せる．pedal に反応がなければ，文字か PageUp・PageDown を割り当てる |

### Command input { #command-input }

| Detail | 説明 |
| --- | --- |
| — | cursor移動，Delete，Backspace，日本語入力に対応します． |
| — | 履歴はsession内だけで保持します．確認の回答は履歴に入りません． |
| — | 補完だけでは操作しません．候補表示中のEnterは候補確定で，もう一度Enterを押すと送信します． |
| — | command を送信すると，現在の主操作へ focus が戻ります．補完候補が表示されているときは Esc で候補を閉じます．候補の表示がないときは Esc で入力内容を残したまま主操作へ戻ります．入力中に状態が変わっても focus は入力欄に残ります． <span class="status status--mock">Mock only</span> |
| — | 複数行の貼り付けは空白でつないだ1行になり，自動送信しません． |

## Bell { #bell }

<span class="status status--mock">模擬のみ</span>

[`nodes/session.yaml`](configuration/recorder.md#session) で `bell: true` にすると，画面ではなく robot を見ている間に起きたことを，端末の bell で知らせます．既定ではオフです．

| 回数 | 場面 |
| --- | --- |
| 1 | episode が始まった．または，時間・step 数・停止の操作・hook の要求で終わった．hook からの知らせ（`notify`）．hook の要求が，`ESTOP`，より新しい自分の操作，またはすでに leader が動かしていることを理由に断られた |
| 2 | 品質の警告がある状態で episode が終わった．開始を断られた．次の episode の準備ができなかった（開始姿勢へ戻れなかったなど）．[hook](../policy/hooks.md#requests) が警告した，leader に引き継がせた，またはほかの理由で要求を断られた |
| 3 | 保存に失敗した（background での保存を含む）．episode 中に node・controller・方策が失敗したか，ひとりでに止まった．`ESTOP` か `FAULT` になった．hook が error を知らせた |

| 項目 | 動作 |
| --- | --- |
| 続けて起きたとき | 間を空けて順に鳴らす．失敗は先に鳴らす．同じ知らせは，1秒以内なら繰り返さない |
| 鳴らない場面 | Discard，開始のほかの自分の操作を断られたとき，`--plain`，`tune-gravity`．別の端末から送った開始・停止・保存（[`roboloom session`](cli.md#session)）では，保存に失敗したときだけ鳴る |
| 端末 | SSH 越しでも，手元の端末が鳴る．端末の設定によっては，鳴らないか，画面の点滅に置き換わる．tmux でも変えられる（`bell-action`・`visual-bell`）．同じ端末で `printf '\a'` を実行すると確かめられる |

## Operations { #operations }

| Detail | 説明 |
| --- | --- |
| — | 操作ボタンか command 欄を使います．[run の操作](cli.md#run-operations) を参照してください． |

| 操作 | 画面での扱い |
| --- | --- |
| `start <task>` | `run` の Start は task 入力欄を開く．teleop 中は現在の姿勢から開始する．`record` と `infer` の Start は，起動時に指定した task を使う．command 欄で `start` の後に task を書くと，その episode だけがその task になる．次の episode は，Discard の後のやり直しも含めて，起動時の task に戻る．task のない `infer` では，入力した task は方策に渡るだけで，保存しないことを log に出す <span class="status status--mock">模擬のみ</span> |
| `stop` | 追従・記録を止める．保存か破棄を待つ episode に品質の警告がある場合は，状態 banner と Save・Discard の上に `Quality: ...` と表示する．各警告は停止時に log にも出る <span class="status status--mock">模擬のみ</span> |
| `finish [success\|failure]` | 記録中に使う．episode を止め，選択をはさまずに，成否を付けて保存する．品質の警告は保存の前には出ない．log と，前回の episode の警告として状態 banner に出る．保存に失敗すると episode は停止したまま残り，もう一度 Save するか Discard できる．実験に `field_choices` があれば，止めたあと，保存の前に [尋ねる](#field-choices)．episode の外と，何も保存しない実行では断る．成否や項目を書き間違えた場合も断り，episode は続く．key は [Key map](#key-map) で割り当てる <span class="status status--mock">模擬のみ</span> |
| `save` | 停止中は Save・`Save success`（`y`）・`Save failure`（`n`）を選ぶ．成否を付けるボタンは `save success`・`save failure` を送る（[episode ごとの記録](../data/recording.md#episode-records)）．command 欄では [項目](../policy/evaluation.md#fields) も付けられる：`save failure cause=slip` <span class="status status--mock">模擬のみ</span> |
| `discard` | ボタン・`d`・command 入力で確認を開き，分かる場合は task と行数を表示する．初期選択は Cancel．**Discard the episode** を選ぶと記録データを破棄する．記録中は dialog を開いている間も記録を続ける <span class="status status--mock">Mock only</span> |
| `home [NAME]` | [Move home](#move-home) か command 欄を使う．`NAME` を省くと設定の既定姿勢へ動く．teleop 中は先にオフへ切り替える．到着後に準備状態を再確認する |
| `load_policy [factory=<module:callable>] [kwargs.<key>=<value> ...]` | command 欄だけで使う．方策の controller が必要．終わるまで方策の行に `loading` と表示し，Start と Teleop は無効になる．読み込みが終わると，log に方策の名前が出る．断ったときは今の方策が残り，次の `start` まで行に `policy not loaded: <理由>` と表示する．[別の方策の読み込み](../policy/run.md#load-policy) <span class="status status--mock">Mock only</span> |
| `release` | 機器の性質（[脱力したときと放置したときの性質](configuration/followers.md#torque-off-and-unattended)）から，支える機器と物を外す機器を示して確認する |
| `estop` | 非常停止．送信失敗・送信済みだが未確認・新しいfollower状態でのESTOP確認を区別する．busやdataflowが切断されている場合の到達は保証できない |
| `quit` | 終了確認を開く |

| 保存のlog | 意味 |
| --- | --- |
| `queued for save (N pending)` | recorderが `save` を受け付けた <span class="status status--mock">模擬のみ</span> |
| `saved dataset episode N 'task' (F frames)` | backgroundでの書き込みが完了した．`N` はdatasetでのepisode番号．同じ行に品質の指標が続くことがある <span class="status status--mock">模擬のみ</span> |
| `episode #<n> 'task' was not saved (<cause>); kept in <path>, retried the next time the dataset is opened for recording` | backgroundでの書き込みが失敗した．外部からの保存は `episode 'task'`，起動時の再試行は `an episode left from an earlier run ('task')` と表示する．reportにspoolのpathがあれば再試行の案内が付く <span class="status status--mock">模擬のみ</span> |
| `the episode was not saved (<cause>); dropped` | 同期書き込みが失敗し，recorderがepisodeを破棄した <span class="status status--mock">模擬のみ</span> |

### Fields asked for when saving { #field-choices }

<span class="status status--mock">模擬のみ</span>

[実験file](configuration/index.md#experiments) に `field_choices` があると，保存のときに，その項目のリストを1つずつ開きます．最後の項目を選ぶと，episode を保存します．

| 項目 | 動作 |
| --- | --- |
| 尋ねる操作 | Save・`Save success`・`Save failure` とその key，`finish`，command 欄の `save` と `finish`．`finish` は先に episode を止める |
| 尋ねない項目 | command で付けた項目．`save failure cause=slip` なら `cause` は尋ねない．command では，リストにない値も付けられる |
| リスト | Cancel（初期選択），`(no value)`，値の順に並ぶ．`(no value)` を選ぶと，実験の `fields` にある項目でも，その episode には付かない |
| Cancel，Esc | 保存しない．episode は停止したまま残り，もう一度保存するか Discard できる |
| ESTOP | `e`・Ctrl-G・F12 で送る．リストは開いたままで，episode はそのあとも保存できる |
| 尋ねずに保存する episode | `--confirm` のない `record` と `infer` が自動で保存する episode（開始時に log に出す）と，`run --plain` の行入力，別の端末，Python からの保存．`--plain` の `--confirm` の prompt は値の一覧を表示するので，項目を入力する |

### After a node failure { #node-failure }

<span class="status status--mock">模擬のみ</span>

| 状況 | 動作 |
| --- | --- |
| dataflow が稼働中に node が異常終了した | 状態 banner に node 名と再起動が必要なことを示す．Start・Home・Teleop・Policy は無効になる．Stop・Save・Discard・Release・ESTOP・Quit は現在の状態で可能な操作を引き続き使える |
| 手動で episode を記録中 | 操作画面が Stop を一度要求する．recorder が停止を確認したら Save か Discard を選び，終了して再起動する |
| 記録計画の episode を記録中 | recorder が稼働していれば episode を破棄し，結果を残す（[途中で終わった回](../data/recording.md#aborted-runs)）．log に node 名と再起動が必要なことを示す |
| recorder が異常終了した | Stop・Save・Discard は `the recorder failed: restart required` を返す．終了して再起動する |

### Latched followers { #latched-followers }

<span class="status status--mock">Mock only</span>

| 状況 | 動作 |
| --- | --- |
| follower が `FAULT`・`ESTOP`・`RELEASED` を報告した | 状態 banner に `<follower> latched <MODE> (<reason>): restart required` を表示する．理由があるときは括弧内に示す．Start・Home・Teleop・Policy は無効になる．Stop・Save・Discard・Release・Quit・ESTOP は現在の状態で可能な操作を引き続き使える |

### Move home { #move-home }

<span class="status status--mock">模擬のみ</span>

| 項目・key | 動作 |
| --- | --- |
| `Pose`・`worst joint`・`dist`・`time` | 姿勢，推定時間が最も長い follower のうち移動量が最大の関節，その移動量（follower の単位），推定時間．設定した timeout を超える見込みの場合は `> timeout!` が出る |
| 利用できない姿勢 | 理由を表示し，選択を無効にする |
| `Moves:` | 動く機器 |
| Enter / Esc / `e` | 選択した姿勢へ動かす / cancel / ESTOP |
| 停止の直後 | すべての follower の状態が停止を伝えるまで，最大1秒待ってから動かす．latch した follower，まだ追従している follower，1秒以上報告のない follower があれば移動を断り，どの機器も動かない |
| 移動の後 | 動く機器がすべて姿勢に着いた時点で操作を終える．leader と follower が揃うまでは待たない．leader が follower から `alignment_tolerance` より離れている間は Start と Teleop を無効にし，理由にその関節と差を出す．leader を follower に合わせてから開始する |
| 起動後の初回移動 | `--home [NAME]` または launcher の `Move home before every episode` を有効にすると，指定した姿勢を選択した状態で dialog が開く．Esc を押すと初回の移動を省略して準備状態を確認する．確定時に Home が使えない場合は移動を省略し，理由を log に出す．移動できる状態に戻ったら `h` を押す．以降の予定された移動は自動で行う |

### Exit confirmation { #exit-confirmation }

| Detail | 説明 |
| --- | --- |
| Ctrl-Q / `q` / `quit` | Cancel を選んだ状態で終了確認を開く．確認文には，終了時に脱力する（またはするかもしれない）機器と，すべきことを示す． |
| session 中の Ctrl-C | 直ちに ESTOP を送り，開いている dialog を閉じ，記録中または停止済みの episode を破棄して follower の torque を維持したまま終了する．保存待ちの処理は完了まで待つ． <span class="status status--mock">Mock only</span> |
| `tune-gravity` の Ctrl-C | Cancel を選んだ状態で保存・破棄の dialog を開く． |

| 選択 | 出る条件 | 動作 |
| --- | --- | --- |
| Cancel | 常に | 操作画面へ戻る |
| followerの保持 | 保持できるfollowerがある（ない場合は「脱力せずに終了」） | followerを保持したまま終了する |
| 脱力して終了 | torqueのあるfollowerがある | 支持を確認してから脱力して終了する |
| Quit and choose options again (followers hold) | CLIから起動した対話端末 | followerを保持したまま終了し，launcherへ戻ってoptionを選び直す |

| Detail | 説明 |
| --- | --- |
| — | followerを保持しても，通電している入力機器は終了時に脱力します． |
| — | UI異常終了時も，脱力の選択が確認済みでなければfollowerを保持します． |
| — | <span class="status status--mock">模擬のみ</span> 終了を確定すると，[保存待ち](../data/recording.md#background-saving) の処理が終わるまで待ちます． |
| — | roboloomのprocessごと止まった場合（強制終了，端末を閉じた）も，dataflowは記録中のepisodeを破棄し，followerを保持させて終わります． |

## record and infer { #record-and-infer }

| Detail | 説明 |
| --- | --- |
| — | `record`・`infer` は準備状態，回数，残り時間，保存結果を表示します． |

| 項目 | 動作 |
| --- | --- |
| 開始 | 準備後に Start を選ぶ．記録計画で home を指定した場合は，[Move home](#move-home) で初回の移動を確定または省略する <span class="status status--mock">Mock only</span> |
| 保存 | 既定では `record` は自動で保存し，`infer` はtaskがある場合に自動で保存する．Stopでepisodeを早く終えた場合も，同じ保存方針を適用する |
| 保存確認 | 時間・step 数・Stop で episode が止まると，`--confirm` では `STOPPED — save or discard` と品質の警告があればその内容を表示する．Save・`Save success`・`Save failure`・Discard から選ぶ．開始や teleop の前に保存か破棄を済ませる．書き込み完了時か保存待ちに入った時点で回数に数える． <span class="status status--mock">模擬のみ</span> |
| 前回の保存の品質 | 最後に保存した episode の[品質の警告](configuration/recorder.md#quality)を，次の episode を保存するまで状態 banner に残す．自動で保存した episode でも残る：`last episode: digit_left: 6% of rows missing (limit 5%)`．警告のある episode が2回以上続くと，`last 3 episodes: ...` のように回数を示し，警告は最後の episode のものを出す．警告のない episode を保存すると消え，破棄した episode では変わらない．次の episode を始めるまでは，警告1件なら80桁に収まる．記録中は task の後ろに出るので，端末の幅が狭いと切れる．保存か破棄を待つ間は，代わりにその episode の警告を `Quality: ...` に出す <span class="status status--mock">模擬のみ</span> |
| Discard | 記録中または保存の判断を待つ間に Discard を確定すると episode を破棄する．同じ episode 番号を再び準備し，home の指定があれば自動で初期姿勢へ移動する <span class="status status--mock">Mock only</span> |
| 方策の停止 | 方策が途中でepisodeを終了するか，記録開始後に方策が開始を拒否した場合，理由と，方策のlog fileのpathをlogに表示してepisodeを破棄する．同じepisode番号で再試行できる．<span class="status status--mock">Mock only</span> |
| 回数 | 指定回数が完了すると終了確認が開く．回数は目安で，終了確認を閉じると，Move home や teleop の切り替えでrobotを動かし，Startで次のepisodeを続けられる（表示は `episode 3 (2 planned)`）．`--plain` は指定回数で終わる |
| episode番号 | `episode 3/10 (dataset episode 42)` は，今回の実行の3回目で，保存すればdatasetの42番になることを示す．前の番号は起動のたびに1から始まる．後ろの番号は0から始まり，前の実行のepisodeから続く．`roboloom label` に渡すのは後ろの番号．保存待ちのepisodeは，保存できたものとして数える．その保存が失敗すると番号は1つ減るので，確定した番号は `saved dataset episode N` の行で確かめる．記録中は，進捗と task の横に入る幅がなければ後ろの番号を省く（25文字の task なら，およそ110桁より狭いとき）．何も保存しない実行では出ない <span class="status status--mock">模擬のみ</span> |

| Detail | 説明 |
| --- | --- |
| — | episode 中は状態 banner の2行目に進捗が出ます． |
| — | `● REC  episode 2/10 (dataset episode 41)  137/500  00:27 / 01:40  [██░░░░░░░░] 27%` |
| — | 長さをstep数で指定すると（`infer --steps`，実験fileの `steps`），現在のepisode内の方策の手数を表示します．ゼロから数え，目標の手数または制限時間でepisodeを終えます．長さを秒数で指定すると，経過時間の割合を表示します．<span class="status status--mock">Mock only</span> |

## Gravity tuning { #gravity-tuning }

| Detail | 説明 |
| --- | --- |
| — | `tune-gravity` は別commandのままです（[`roboloom tune-gravity`](cli.md#tune-gravity)）．同じbusを開くdataflowを先に止めます．一覧で関節を選び，Detailsで関節の説明と実測・model・送信電流（mA）を確認します．`OptionList` と command 欄で次を共用します． |
| — | `joint <name>`<br>`gain +`<br>`gain -`<br>`hold +`<br>`hold -`<br>`compare`<br>`resume`<br>`save`<br>`estop`<br>`quit` |

| key | 動作 | 範囲 |
| --- | --- | --- |
| `]` / `[` | 選んだ関節のgainを上げる・下げる | 0.1刻みで[0, 3] |
| `=` / `-` | holdを上げる・下げる | 5 mA刻みで[0, 100] |
| `0` | 重力の比較 | — |
| `j` / `k` | 次または前の関節を選ぶ | — |
| `r` | 支持後に通常のSTOPPEDから再開する | — |
| Ctrl-G | 次の制御処理で脱力してESTOPをlatchする．再起動までresumeでも再通電できない | — |

| Detail | 説明 |
| --- | --- |
| — | 文字keyは入力欄・確認以外で使えます．機器open・通電・読み出し・値の変更・closeは，設定周期で動く1本の制御threadが担当します．file保存は値のsnapshotを別threadへ渡し，保存中の変更は未保存として残します．終了はCancel・Save and quit・Discard and quitから選び，初期選択はCancelです．実機での準備と値の読み方は [重力調整](../explanation/gravity-compensation.md) を参照してください． |

## Plain mode and Python API { #plain-mode }

| 起動 | 動作 |
| --- | --- |
| `run --plain` | 行入力を維持する |
| `record --plain`・`infer --plain` | episode を自動で開始する．stdin が TTY なら，`--home [NAME]` は初回の移動前，`--confirm` は保存前に確認する <span class="status status--mock">Mock only</span> |
| 非TTY | 自動でこれらの経路を選ぶ |
| `tune-gravity`（非TTY） | deviceを開く前に拒否する |

| Detail | 説明 |
| --- | --- |
| — | `Session.launch(..., screen="auto")` は約10 HzのRich状態表示を維持します．stdinを読まないので，`print()`・`input()` と既存の操作者向け終了確認を引き続き使えます．`screen=False` で表示，`operator=None` で操作者への確認を無効にします．CLIのTextual Backendは両方を指定し，画面内で確認します．[Session](python-api/session.md) も参照してください． |

## Extending the display { #extending-the-display }

| Detail | 説明 |
| --- | --- |
| — | 通常の拡張は，既存のfollower・input・sensor・controller登録と状態通知を使います．`StatusReporter` で標準のrole・level・timestamp・fieldsを通知し，項目名には単位を含めます．共通画面は関節数・名前・ID・単位を固定しません．未知の役割・項目も汎用key/valueで表示します． |
| — | 専用表示が必要な場合だけ，起動前にPresenterを明示登録します．機種（node YAMLの `type`），役割Presenter，既存の `ui.render.RENDERERS` の役割表示，汎用表示の順に選びます．Presenterは `NodeSnapshot` を受け取り `Presentation` を返し，Widgetやdeviceを扱いません． |
| — | `register_presenter(kind="my_stage")` / `register_presenter(role="my_role")`: `NodeSnapshot` → `Presentation(state, explanation, values)`（`values` は表示する項目の名前と文字列の組） |
| — | 役割別には `role="my_role"` を指定します．Backendは型付きの `Snapshot` / `Capabilities` / `Operation` を渡し，`ui.models.Backend` の契約で操作要求を受け取ります．Operationに利用可否・理由・確認条件をまとめ，menuと入力欄が共用します．Backendと機器実装はTextual Widgetに依存しません．拡張は明示的なPython登録に限り，外部pluginの自動探索や新しい設定形式はありません． |
| — | thread通知は [Textualのmessage](https://textual.textualize.io/guide/workers/) を使います．testはfake Backend・MockBusと [run_test / Pilot](https://textual.textualize.io/guide/testing/) を使います．mock成功は実機の停止時間や収集品質を保証しません． |

## Hook status { #hooks }

| Field | Unit | 意味 |
| --- | --- | --- |
| `hook_ms` <span class="status status--mock">Mock only</span> | ms | 直近の周期の step hook の合計時間 |
| `hook_max_ms` <span class="status status--mock">Mock only</span> | ms | この episode の合計時間の最大値 |
| `hook_errors` <span class="status status--mock">Mock only</span> | count | この episode の step error，barrier failure，event handler の例外の数 |
| `hook_error` <span class="status status--mock">Mock only</span> | — | error があった hook ごとの最後の error：`<hook>: <error>` |
| `log` <span class="status status--mock">Mock only</span> | path | traceback が入っている，その node の log file．方策の失敗，開始や teleop への切り替えの拒否，hook の error の後に出る |
| `hook_over` <span class="status status--mock">Mock only</span> | count | measured budget を超えた hook call の数 |
| `filtered` <span class="status status--mock">Mock only</span> | periods | この episode で chain が変更した周期数（policy と teleop） |
| `hooks` <span class="status status--mock">Mock only</span> | — | hook の名前ごとの `changed`（周期数），`errors`，`over`，`max_ms`，`last_error`，`notes`（`ctx.note` の値ごとの最後のもの）．node の詳細に出て，1 行の要約には出ない |

[episodeのhook](../data/episode-hooks.md) の `hooks` node は，[別の項目](configuration/hooks.md#status) を持ちます．
