# 記録と再開

episodeを保存・破棄する流れと，保存したdatasetに残るものです．recorderの設定keyは [recorderの設定](../reference/configuration/recorder.md#recorder)，commandは [CLI](../reference/cli.md#record) にあります．

## 保存と破棄 { #save-and-discard }

- episodeは `start` で始まり，`stop` で止まります．止めたepisodeは，`save` で保存するか `discard` で捨てます．`roboloom record` と `Session.record` は，止めたあと保存します（[残すepisodeを選ぶ](#choosing-episodes)）．
- dora dataflowでは，既定で `save` は停止したepisodeを保存待ちにします．`background_save: false` ではdatasetへの書き込み完了を待ちます．`InProcessSession` は常に同期保存します．
- episodeの途中でcontrollerが失敗したとき（方策の例外など）と，followerがFAULT・ESTOPになったときは，そのepisodeを破棄します．行は残りませんが，結果は別のfileに残します（[途中で終わった回](#aborted-runs)）．
- Pythonの操作は [Session](../reference/python-api/session.md) にあります．

## Live view（Rerun） { #live-view }

<span class="status status--mock">模擬のみ</span> `viz` extra を install すると，`viewer` option で観測，follower ごとの行動（`action.<follower>`），取得からの経過時間（`meta/<stream>/capture_age_ms`），session の event（`start`，`stop`，`save`，`discard`）を live 表示できます．`run`，`record`，`infer` のどれでも使え，dataset 名は同じです．[Installation](../get-started/installation.md)

```bash
uv run roboloom record <robot> --with digit,viewer --task "pick" --seconds 30
uv run roboloom infer <robot> --seconds 20 --with viewer
```

1. `viewer` を有効にして実行します．既定では node が robot 側 PC の Rerun server を自動で起動または再利用します．対話画面で `viewer` node を選ぶと，Selected node の詳細に共有用の URL（`url`）と localhost の URL（`local_url`）が表示されます．`--plain` では，実行の [log directory](../reference/configuration/index.md#logs)（`.roboloom/<robot>/logs/<dataset name>-<time>/`）にある `viewer.log` で確認できます．
2. 手元の PC の browser で共有用の URL を開きます．robot 側 PC の host 名を解決できない場合は，`nodes/viewer.yaml` の `public_host` に手元から接続できる host 名または IP を設定し，改めて実行します．firewall により web viewer や gRPC の port に接続できない場合があります．
3. SSH や Orca などの IDE からは，両方の port を同じ番号で手元に転送し，表示された localhost の URL を開きます．既定では viewer のページが `9090`，data stream が `9876` です．

```bash
ssh -N -L 9090:127.0.0.1:9090 -L 9876:127.0.0.1:9876 <robot-host>
```

- ページが開いても `Failed to fetch` と表示される場合は，gRPC server がページの origin（scheme・host・port）を許可しているか確認します．新しく起動する server は共有 URL の origin を自動で許可します．ほかのページの origin や glob pattern は `nodes/viewer.yaml` の `cors_allow_origins` に追加します．
- robot 側 PC の画面でも web viewer を開く場合は，`nodes/viewer.yaml` に `open_browser: true` を設定します．
- `roboloom` timeline をさかのぼると過去の画像や scalar sample を確認できます．Rerun は memory 上限に達すると古い live data から破棄します．`.rrd` file に残すには `save` を設定します．
- 実行終了後も server は動き続けるため，browser での閲覧を続けられ，次の実行でも再利用できます．再利用した server は起動時の CORS 設定を使います．新しい設定を適用する場合は，次の実行前に server を停止します．node が起動した server を止めるには，robot 側 PC で `kill -INT -- -12345` を実行し，`12345` を，server を起動した実行の `viewer.log` にある PID（`Rerun web viewer (PID 12345): ...`）に置き換えます．先頭の負号により server の process group に signal を送ります．

設定 key，出力 mode，entity path，status は [Live viewer（viewer）](../reference/configuration/viewer.md) に，process と timeline の設計は [viewer を独立した node にする理由](../explanation/viewer.md) にあります．

## background保存 { #background-saving }

<span class="status status--mock">模擬のみ</span> mock dataflowと合成frameで確かめています．`roboloom run`，`roboloom record`，Pythonの `Session` で既定で使います．

```mermaid
sequenceDiagram
  participant O as Operator / Session
  participant R as Recorder
  participant S as Saver thread
  participant D as LeRobot dataset
  O->>R: start → record → stop
  O->>R: save
  R->>S: enqueue ready spool
  R-->>O: queued, recorder idle
  par Next episode
    O->>R: start (if below limit)
  and Background save
    S->>D: import and commit
    S-->>O: saved or error
  end
```

| 手順 | 動作 |
| --- | --- |
| `start` → `stop` | recorderは `<dataset root>/roboloom_spool/<seq>/` にepisodeを一時保存します．記録中に，2次元または3・4 channelの `uint8` 画像をPNGで，それ以外の画像配列を `.npy` で書きます．`stop` は画像の書き込み完了を待ち，保持していた画像以外のfeatureを `rows.npz` に書きます． |
| `save` | `ready: true` を含む `episode.json` を書き，保存待ちに入れた時点で戻ります．1本の保存threadが順にepisodeを取り込み，保存journalを使って書き込みます．保存が確定したepisodeのspool directoryを取り除きます． |
| 次の `start` | recorderとcontrollerの準備ができており，[記録開始の条件](#recorder-start-checks)を満たせばすぐ開始できます． |
| 保存の失敗 | datasetを保存前の状態に戻し，episodeは再試行できる状態でspoolに残します．recorderはerrorとUTCの時刻を `episode.json` の `failures` に追記しようとします．次のepisodeを記録中にerrorが届く場合があります．後続の保存は続きます． |
| `quit` / `Session.close()` | 未確定のepisodeを破棄し，保存待ちの処理が終わるまで待ちます．`Session.close()` は保存待ちがあれば `saving N queued episodes ...` と通知します． |

保存に失敗した場合やrecorderのprocessが異常終了した場合は，同じdatasetを記録用に開き直します．recorderは途中の書き込みを戻し，未確定のspool内のepisode（停止したまま保存を指示しなかったものを含む）を取り除き，受け付け済みのepisodeを再び保存待ちに入れます．起動時の警告に保存待ちの件数と，そのうち過去に失敗した件数が出ます．書き込みの確定後にspoolの削除が中断しても，保存済みのepisodeは1件だけ残ります．`background_save: false` でもこの復旧処理は動きます．

commit receiptを書いた後の処理でerrorが発生した場合，recorderはepisodeを保存済みとして報告し，errorの内容を警告に含めます．

uploadや学習の前にsessionを終了し，`roboloom check-dataset` に `episode spool:` の通知がないか確認します．保存待ち・未確定のepisodeが残っていたら，同じdatasetを記録用に開き直して `quit` で復旧を完了し，再検査します．`--recover` が修復するのは途中のdataset書き込みです．[datasetの検査](check-and-train.md#check-dataset) を参照してください．

同期保存にするには，[nodes/recorder.yaml](../reference/configuration/recorder.md#recorder) に `background_save: false` を指定します．`streaming_encoding: true` を使う場合もこの指定が必要です．

### 記録開始の条件 { #recorder-start-checks }

<span class="status status--mock">模擬のみ</span> doraのrecorderはepisodeの開始前に次の条件を確認します．

| `start` を拒否する条件 | 対応 |
| --- | --- |
| datasetのあるfilesystemの空き容量が `min_free_gb`（既定は `10` GB）未満 | そのfilesystemに空き容量を確保します．recorderが十分な空き容量を報告すると `wait_ready()` を続行できます．直接呼んだ `start` が拒否された場合は再試行します．`min_free_gb: 0` でこの制限を無効にします． |
| `pending_saves` が `max_pending_saves` に達した（background保存中の1件を含む） | 保存が1件終わってから `start` を再試行します． |
| 今回の実行中に受け付けた保存が2回以上連続で失敗した | `wait_ready()` がこの上限に達したことを検知すると，直ちに `SessionError` になります．原因を解消し，同じdatasetで記録を再起動すると残ったepisodeを再試行します．同期保存と `save_id` があるbackground保存を数えます．集計対象の保存に成功すると連続失敗数は0に戻ります．起動時の再試行の結果は別途報告されます． |
| 入力かsensorが返す値が，宣言と違う（`frame()` と `features()` の間で，列の過不足，dtypeか形の違いがある）か，`frame()` が例外を上げる．このまま録っても保存できない | messageにnodeの名前と，列の名前か例外が出ます．classを直して起動し直します．まだsampleを送っていないものは，その間に記録する値（`frame(None)`）で確かめ，messageにもそう出ます．最初のsampleを待って `start` を再試行するか，その値を直します．この確認は，`start` がfollowerと方策に届いた後に行います．そのため，試すたびに，両方を止めるまでの短い間，方策が動き，腕も動くことがあります． |

### 実機での確かめ方 { #checking-on-hardware }

<span class="status status--mock">模擬のみ</span> [roboloomのcheckout](../contribution/index.md) から実行します．RealSenseを設定したRakuda2を使い，`background_save: true` にします．普段 `gravity` を使い，DIGITも含める場合は `--with gravity,digit` を渡します．`--with` は既定のoptionを置き換えるので，使うoptionをすべて指定します．検査専用のdatasetを使います．既定は `datasets/rakuda2-bgsave-check` で，`--root` で別のdirectoryを選べます．

```bash
uv run python scripts/check_background_save.py compare rakuda2 --seconds 30 --episodes 5
uv run python scripts/check_background_save.py limit rakuda2 --seconds 1
uv run python scripts/check_background_save.py crash rakuda2 --seconds 20
```

各episodeの前にleaderをfollowerに合わせます．次のStartは各checkの条件を満たすとすぐ実行するので，episodeの間も両者を合わせておきます．`compare` では両方のgroupで同じように動かします．

| Check | 手順と記録時間の目安 |
| --- | --- |
| `compare` | Start前に保存待ちをすべて処理するepisodeを5回，Save直後にStartするepisodeを5回記録します．記録に5分かかり，起動と保存の時間が加わります． |
| `limit` | 1秒のepisodeを続けて記録し，保存待ちが上限に達したときのStartを確認します．拒否されたら保存完了を待ち，もう1 episodeを記録して保存します．記録は最大 `max_pending_saves + 3` 秒で，commandと保存の時間が加わります． |
| `crash` | 20秒間記録したあと，保存待ちがある間にrecorderだけを `SIGKILL` で強制終了します．scriptはdataflowを閉じ，同じdatasetを開き直して復旧を確かめます．確認，再起動，保存の時間が加わります． |

`crash` では確認を入力する前にleaderとfollowerの腕を支え，終了から再起動まで支え続けます．記録は強制終了の前に停止します．scriptがdataflowを閉じるまで，Doraと他のnodeが動き続ける場合があります．通常の終了処理ではfollowerは停止し，位置制御の関節は保持を続けることがあります．電流制御の関節はdeviceを閉じたときやwatchdogが作動したときに保持力を失うことがあります．

| 結果・指標 | 確認すること |
| --- | --- |
| 欠損率 | sourceごとの `missing_rate` とfollowerごとの `action_missing_rate` を比べます．重複ありのgroupの平均が0.01より大きく増えるか，設定の品質上限を超えると，`compare` は警告を出します． |
| 処理時間 | 記録の `queue_ms` と `latency_ms` のp99・最大値，followerごとの `control_interval_ms` の最大値を比べます．queueとlatencyの増加を確認します．制御周期は設定の品質上限とも照合します． |
| `PASS` | 期待した動作を観測し，datasetの検査を通過しました． |
| `WARN` | `compare` はStart時の保存との重なりを確認できなかったか，指標が比較または品質の上限を超えました． |
| `SKIP` | 保存待ちが上限に達しなかったか，強制終了の前に保存が完了したか，操作者が強制終了を取りやめました．保存の負荷を上げるには，記録時間を延ばすかsensorを増やします． |
| `FAIL` | command，保存，datasetの検査，または復旧の確認に失敗しました． |

scriptは，robotのほかのlogと同じ場所にあるsessionのlog directory（`.roboloom/<robot>/logs/bgsave-check-<時刻>/`．`crash` の再起動分はその下の `recovery/`）に `background-save-result.json` を書き，そのpathを表示します．JSONは実機での結果と一緒に残してください．引数，roboloomのversion，時系列，episodeごとの指標，判定を含みます．

**操作画面のチェック項目**．専用の `dataset.root` を持つ [検査用experiment](../reference/configuration/index.md#experiments) を用意して実行します．

```bash
uv run roboloom run rakuda2 --experiment ./bgsave-screen.yaml
```

- leaderを合わせます．episodeを記録してStop，Saveを選び，recorder行に `saving 1 queued` が出ることを確かめます．保存待ちに空きがあれば，すぐStartできます．
- 保存待ちが `max_pending_saves` 件の状態でStartし，`N episodes are waiting to be saved (max_pending_saves M); wait, then retry start` が出ることを確かめます．
- 保存待ちの処理が終わるとlogに `saved dataset episode N '...'` が出ることを確かめます．
- 保存待ちがある間に終了し，保存が終わってから操作画面が閉じることを確かめます．終了後に検査用datasetを調べます．
- 保存に失敗した場合は，操作画面に `episode #<n> '...' was not saved (<cause>); kept in <path>, retried the next time the dataset is opened for recording` がerrorとして出ることを確かめます．

## 再開 { #resuming }

同じdatasetに次のepisodeを追記できます．再開時はFPSとfeatureの互換性を検査します．記録するfeatureを変えるoptionには `dataset` を付け，datasetを分けます（[起動option](../reference/configuration/index.md#launch-options)）．

以前の版が小数の `dataset_fps` から作ったdatasetは，`meta/info.json` に `"fps": 15.0` が残っていて，LeRobotが動画を保存できません．recorderはこのdatasetへの動画の追記を拒否し，直し方（`"fps": 15`）を示します．動画のないdatasetには，今までどおり追記できます．

## 保存したepisodeの扱い { #saved-episodes }

- 保存が完了すると，そのepisodeのfileを閉じます．保存済みと報告されたepisodeは，そのあとprocessが強制終了されても読めます．
- そのため，data・episodeのmetadata・動画は1 episodeにつき1 fileです（LeRobotで `resume` を繰り返したときと同じ配置）．Hubに上げる前にfileをまとめたい場合は，LeRobotの集約toolを使います．
- 保存が失敗した場合（diskの空きがないなど）は，datasetを保存前の状態に戻します．[background保存](#background-saving) に失敗したepisodeはspoolに残ります．同期書き込みに失敗したepisodeは破棄します．
- datasetへの書き込みの途中でprocessが止まった場合は，記録再開時または `check-dataset --recover` で保存journalを使って途中の書き込みを戻します．[background保存](#background-saving) で受け付け済みのepisodeは，記録再開時にspoolから取り込み直します．
- 動画の長さがepisodeの行数と合わない場合（画像を書けなかったなど）は，保存の失敗として扱います．
- 対象はprocessの異常終了です．電源断までは保証しません（LeRobotがfileをdiskへ同期しないため）．

## datasetのmetadata { #metadata }

`meta/roboloom.json` に，datasetを作ったroboloomの版，`action` と `observation.state` の各要素の単位，episodeを保存した起動ごとのoptionと設定（`meta/roboloom_config/<名前>.json`．nodeの値をそのまま写したもの）を残します．nodeのfileが指す別のfile（重力model，調整値，校正）は写しません．

起動時に方策のfactoryやkwargsを上書きすると，`sessions[].policy` に上書きした `factory`・`kwargs` の項目が入ります．設定のsnapshotには，設定file，実験file，[`--set`](../reference/cli.md#set) による値を残します．<span class="status status--mock">Mock only</span>

[`roboloom delete-episodes`](check-and-train.md#delete-episodes) で作ったdatasetには，`edited` のリストがあります．1回の削除ごとに，`date`，`removed_episodes`（元のdatasetでの番号），`reason`，`by`（roboloomの版），`source`（元のdatasetのdirectory名）が入ります．<span class="status status--mock">模擬のみ</span>

## episodeごとの記録 { #episode-records }

datasetへの書き込みが成功すると，recorderは `meta/roboloom_episodes.jsonl` への1行（JSON）の追記を試みます．このfileへの追記が中断・失敗した場合も，datasetへの書き込みは確定したままです．

| key | 内容 |
| --- | --- |
| `episode` | datasetの中のepisodeの番号 |
| `saved` | 保存した時刻 |
| `task`，`frames` | task と行数 |
| `metrics` | recorderの指標（欠損率，有効な行動の割合，制御周期の分布） |
| `controllers` | `save` を指示したときの各controllerの状態．方策では `infer_ms`・`infer_max_ms`（推論時間），`dropped`（非同期の推論で遅れて捨てた手数），`error`（そのとき [方策server](../policy/remote.md#restart) が切れていた場合も入る），`hook_errors` と `hook_error`（hook），`log`（error の後，その node の log file）など |
| `controllers.<controller>.policy` | 読み込んだ方策のfactory，kwargs，fileのmetadata，または方策serverの接続設定．任意の `describe` の結果か `describe_error` も入る．[記録される方策のmetadata](../policy/run.md#policy-metadata) <span class="status status--mock">Mock only</span> |
| `controllers.<controller>.hooks` | その episode で各 hook がしたこと．hook の名前ごとに `changed`（action を変えた周期数），`errors`，`over`，`max_ms`，`last_error`，`notes`（`ctx.note` の値ごとの最後のもの）．policy node が episode の終わりに送る最後の status の値で，それより先に `save` した場合（推論の途中など）や，途中で打ち切った場合は，最後の約 250 ms の分が入らないことがある．`on_episode_ended` の error も入らないことがある．[行ごとに残す値](../policy/hooks.md#record)は YAML で宣言する <span class="status status--mock">Mock only</span> |
| `label`，`note` | 評価の成否（`success`・`failure`．付けなければ `null`）とメモ |
| `fields` | episodeに付けた名前と値．例：`{"object": "cup", "cause": "slip"}`（[条件と失敗の種類](../policy/evaluation.md#fields)）．[実験file](../reference/configuration/index.md#experiments) の `fields` と，[episodeのhook](episode-hooks.md#record) が足した値も入る．同じ名前があれば，保存のときに渡した値，hookの値，実験fileの値の順に優先する．どれもなければ，このkeyはない <span class="status status--mock">模擬のみ</span> |
| `requests` | hookが [`request`](../policy/hooks.md#requests) で求めたこと．順に，`t_s`（開始からの秒数），`hook`，`command`（`teleop` か `stop`），`reason`，`accepted`，`refused`（断った理由．断っていなければ空）．なければ，このkeyはない <span class="status status--mock">模擬のみ</span> |

- 成否は保存のときに付けます：Pythonの `save(label=...)`・`record(..., label=...)`（[評価の成否を残す](../policy/evaluation.md#labels)），操作画面のcommand欄や `--plain` の行入力で `save success`・`save failure`，別端末から `roboloom session save success`．
- あとから付ける・付け直すときは `roboloom label [robot] <episode> success|failure` を使います（[CLI](../reference/cli.md#label)）．メモと `fields` も付けられます．`episode`，`label`，`labelled`（付けた時刻）と，あれば `note` と `fields` を持つ行を追記します．1つだけを変えたときも，行には変更後の成否・メモ・`fields` がすべて入ります．読むときは，同じepisodeの行をあとのものを優先して重ねます．行を書き換えることはありません．[episodeのhook](episode-hooks.md#record) が保存のあとに記録した値も，同じ形の行として追記します．ただし `labelled` は変えません．保存のあとに人が付けたものがあるときだけ，その時刻が入ります．
- `roboloom check-dataset` が，成否の数を表示します．
- LeRobotはこのfileを読みません．学習には影響しません．保存に失敗したepisodeと破棄したepisodeの行はありません．[途中で終わった回](#aborted-runs) は別のfileに残ります．
- Pythonからは `roboloom.recording.episodes.read(...)` で読めます（[Python API：記録](../reference/python-api/recording.md)）．学習から除くepisodeを選ぶ例は [悪いepisodeを除く](check-and-train.md#excluding-episodes) にあります．

## 途中で終わった回 { #aborted-runs }

<span class="status status--mock">模擬のみ</span> ESTOP，FAULT，失敗で途中で終わった回は破棄し，その結果だけを `meta/roboloom_aborted.jsonl` に1行（JSON）で追記します．評価では，成功しなかった回として数えられます．fileは，そのような回がはじめて出たときにできます．

| key | 内容 |
| --- | --- |
| `aborted` | 破棄した時刻 |
| `ended` | 終わった理由（次の表） |
| `node`，`reason` | 起きたnode（分からなければ空）と，そのmessage（1024 byteまで） |
| `task`，`frames` | task と，捨てた行数 |
| `controllers` | 破棄したときの各controllerの状態．keyは [episodeごとの記録](#episode-records) と同じ |
| `fields` | [実験file](../reference/configuration/index.md#experiments) の `fields`，[episodeのhook](episode-hooks.md#record) が破棄の前に足した値，`record(..., fields={...})` で渡した値．同じ名前があれば，後に挙げたものを優先する．`fields` に渡した関数は呼ばない．どれもなければ，このkeyはない |
| `requests` | 終わる前にhookが求めたこと．[episodeごとの記録](#episode-records) と同じ．なければ，このkeyはない |

| `ended` | どんなとき |
| --- | --- |
| `estop` | 操作画面・別の端末・PythonからのESTOP，またはfollowerがESTOPになった |
| `fault` | followerがFAULTになった |
| `policy` | 最初のactionのあとで方策が例外を出したか，自分で止まった |
| `controller` | 方策以外のcontrollerが失敗した |
| `node` | nodeが異常終了したか，followerの状態が届かなくなった |
| `interrupt` | `--plain` かPythonでのCtrl-C，または途中でのトルクの解放 |

- 書くのは `roboloom record`，taskを付けた `roboloom infer`，`Session.record` です．自分で `start` と `stop` を呼ぶときは，`Session.discard(aborted={"ended": "fault", "reason": "..."})` を使います．
- 数えないもの：操作者が破棄したepisode，`keep` が退けたepisode，終了（quit），`on_tick` が出した例外，方策が開始を拒否した回（最初のactionの前に例外を出した場合など），回が終わったあとのESTOPとCtrl-C（`--confirm` のpromptなど）．
- recorderかdataflow全体が止まったとき，起動したprocessが強制終了したときは，書けません．`roboloom run` で手動で始めたepisodeと，保存中に失われたepisodeも対象外です．
- 行に `episode` はありません．datasetの中の番号を持たないので，episodeの番号と `meta/roboloom_episodes.jsonl` は変わりません．LeRobotはこのfileを読みません．
- `roboloom check-dataset` が件数を表示します：`aborted: 2 runs ended early and were not saved (1 estop, 1 policy)`．数えたくない回は，その行を消します．
- Pythonからは `roboloom.recording.episodes.read_aborted(...)` で読めます（[Python API：記録](../reference/python-api/recording.md)）．

## 残すepisodeを選ぶ { #choosing-episodes }

- `record` は，停止したあと，保存する前に `keep(result)` を呼びます．
  - `False` を返すと，そのepisodeを破棄します．
- `result` に入っているもの：
  - `metrics`：recorder の指標．欠損率，有効な行動の割合，制御周期の分布．
  - `warnings`：品質の上限を超えた項目．`result.ok` は警告がないときに真です．
- 品質の上限は，`nodes/recorder.yaml` の `quality` で変えられます（[品質の上限](../reference/configuration/recorder.md#quality)）．
  - `max_missing_rate`（既定 0.05）
  - `min_action_valid_rate`（既定 0.9）
  - `max_interval_ms`（既定 100）
- `control_interval_ms` と `action_missing_rate`（指令のなかった行の割合）はfollowerごとで，警告にはfollowerの名前が出ます．
- `roboloom record` と `infer` は，既定では確認せずに保存します．その場合も，操作画面は最後に保存したepisodeの警告を次の保存まで表示します（[操作画面](../reference/operator-screen.md#record-and-infer)）．<span class="status status--mock">模擬のみ</span>

```python
ok = s.record("pick up the cup", 30, keep=lambda ep: ep.ok)
```
