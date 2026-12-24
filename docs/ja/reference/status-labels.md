# Status labels

| Detail | 説明 |
| --- | --- |
| — | 機能，機体，設定のkeyがどこまで確かめられているかを，次の4つのlabelで示します．ページの冒頭，見出し，表の行に付けます．labelのない項目は，そのページの機能と同じ状態です． |

## Labels { #labels }

| label | 意味 |
| --- | --- |
| <span class="status status--verified">Hardware-verified</span> | 実機で動かして確かめた |
| <span class="status status--mock">Mock only</span> | 実装があり，testと模擬（`--mock`）の dataflow で確かめた．実機では確かめていない |
| <span class="status status--dev">In development</span> | 実装の途中か，実機で一度も動かしていない |
| <span class="status status--design">Design only</span> | 設計の段階．使える機能として扱わない |

## Current status { #current }

| 対象 | 状態 |
| --- | --- |
| [実験fileの継承（`extends`）](configuration/index.md#experiment-extends)，実験fileの [`dataset.fps` とrecorderの設定](configuration/index.md#experiments)，[`--set`](cli.md#set) | <span class="status status--mock">Mock only</span> |
| Local hooks、policy teleop hooks、lifecycle events、`action.filtered` | <span class="status status--mock">Mock only</span> |
| [episodeのhook](../data/episode-hooks.md)（設定の `hooks:`），`check_start`，`HookLink` | <span class="status status--mock">Mock only</span> |
| [status と episode の記録に残る hook ごとの結果と，note を dataset の column にする `hooks[].record`](../policy/hooks.md#record) | <span class="status status--mock">Mock only</span> |
| [操作者に知らせる，leader に引き継ぐ，episode を終える hook（`notify`，`request`，`hooks[].requests`）](../policy/hooks.md#requests)と `Session.stop_request` | <span class="status status--mock">Mock only</span> |
| [`teleop_hold`](../policy/intervention.md#teleop-hold) | <span class="status status--mock">Mock only</span> |
| [`pickup_blend_s`](configuration/controllers.md#joint) | <span class="status status--mock">Mock only</span> |
| [`teleop_sync`](../policy/intervention.md#teleop-sync) | <span class="status status--mock">Mock only</span> |
| Rakuda2 の teleop 収集 | <span class="status status--verified">Hardware-verified</span> |
| [Rakuda2の関節の一部だけを使う構成](../robots/rakuda2/index.md#joint-subset)（`joints`，`unused`） | <span class="status status--mock">Mock only</span> |
| 重力補償 | <span class="status status--verified">Hardware-verified</span> |
| DIGIT を含む収集 | <span class="status status--verified">Hardware-verified</span> |
| [DIGIT の継ぎ目のある frame への対策](../sensors/digit.md#row-seam)（`seam_check`，`recover_after`，`warmup_frames`） | <span class="status status--mock">Mock only</span> |
| [DIGIT の貼り付けられた行の帯の破棄](../sensors/digit.md#band)（`find_band`，`bands`．QVGA は Rakuda2 で確認，VGA は未検証） | <span class="status status--verified">Hardware-verified</span> |
| [DIGIT の V4L2 backend](../sensors/digit.md#backend)（`backend: v4l2`．Linux での既定．QVGA の 60 fps と 30 fps を Rakuda2 で確認，VGA は未検証） | <span class="status status--verified">Hardware-verified</span> |
| [DIGITとUSB cameraの最新frame配信](../sensors/index.md#latest-frame) (`latest_frame`) | <span class="status status--mock">Mock only</span> |
| Rakuda2 での自作の方策による推論と介入（`policy`，`policy_teleop`） | <span class="status status--verified">Hardware-verified</span> |
| LeRobot のcheckpoint（`roboloom.policy.lerobot:load`），`lerobot-train` | <span class="status status--mock">Mock only</span>（PiPER＋Pika） |
| [推論のepisodeごとの手数集計と，方策の途中停止時の破棄](../policy/run.md#rate-and-steps) | <span class="status status--mock">Mock only</span> |
| [traceback を含む node ごとの log file と，controller の状態の `hook_error`・`log`](../policy/custom.md#output) | <span class="status status--mock">Mock only</span> |
| [方策に渡す観測の時刻（`timing`）](../policy/custom.md#timing) | <span class="status status--mock">Mock only</span> |
| [episode の外での別の方策の読み込み（`load_policy`）](../policy/run.md#load-policy) | <span class="status status--mock">Mock only</span> |
| [起動し直した方策 server への再接続](../policy/remote.md#restart) | <span class="status status--mock">Mock only</span> |
| [記録したepisodeでの方策とhookの確認（`check-policy`）](../policy/evaluation.md#check-policy) | <span class="status status--mock">Mock only</span> |
| [評価datasetの方策とcheckpointのmetadata](../policy/run.md#policy-metadata) | <span class="status status--mock">Mock only</span> |
| [途中で終わった回の結果](../data/recording.md#aborted-runs)（`meta/roboloom_aborted.jsonl`） | <span class="status status--mock">Mock only</span> |
| [同期推論後の観測の鮮度と，chunkの途中破棄の表示](configuration/policy.md#inference) | <span class="status status--mock">Mock only</span> |
| RealSense | <span class="status status--verified">Hardware-verified</span> |
| 非同期の推論，記録の再生（replay），別processの方策（`serve-policy`） | <span class="status status--mock">Mock only</span> |
| [episodeのbackground保存](../data/recording.md#background-saving) | <span class="status status--mock">Mock only</span>（mock dataflowと合成frame） |
| [記録開始の条件](../data/recording.md#recorder-start-checks)（diskの空き容量，連続保存失敗，保存できない列） | <span class="status status--mock">Mock only</span> |
| [health の異常による follower の位置保持と latch 中の検査](configuration/followers.md#health) | <span class="status status--mock">Mock only</span> |
| [episodeの保存確認と記録計画中のDiscard](operator-screen.md#record-and-infer) | <span class="status status--mock">Mock only</span> |
| [送信・Esc 後の command 欄の focus](operator-screen.md#command-input)，[Discard の確認](operator-screen.md#operations)，[初回の home 移動の確認](operator-screen.md#move-home) | <span class="status status--mock">Mock only</span> |
| [latch した follower の警告と移動制限](operator-screen.md#latched-followers)，[launcher の policy 選択](operator-screen.md#launcher-screens) | <span class="status status--mock">Mock only</span> |
| [node 障害後の停止・保存・破棄](operator-screen.md#node-failure) | <span class="status status--mock">Mock only</span> |
| [Ctrl-C による ESTOP と保持終了](operator-screen.md#exit-confirmation)，[Session.abort()](python-api/session.md) | <span class="status status--mock">Mock only</span> |
| [最新のsampleをscriptから読む（`Session.latest`），`on_tick` でepisodeを終える](python-api/session.md#latest) | <span class="status status--mock">Mock only</span> |
| [保存前の品質の警告](operator-screen.md#operations) | <span class="status status--mock">Mock only</span> |
| [成否を付ける key と `finish`](operator-screen.md#operations)，[key の割り当て](operator-screen.md#key-map) | <span class="status status--mock">Mock only</span> |
| [実験の episode に付ける項目と，保存のときに尋ねる項目](operator-screen.md#field-choices)（`fields`・`field_choices`） | <span class="status status--mock">Mock only</span> |
| [操作画面の bell](operator-screen.md#bell) | <span class="status status--mock">Mock only</span> |
| [Rerun での live 表示](../reference/configuration/viewer.md)（`viewer` node，`viz` extra） | <span class="status status--mock">Mock only</span> |
| PiPER，Pika（Gripper，Sense，手首camera），Web camera，音声 | <span class="status status--dev">In development</span> |
| 力の逆送（`feedback`），推定器（`estimators`） | <span class="status status--mock">Mock only</span>（中断中） |
| bilateral制御の設計の段階 6 以降 | <span class="status status--design">Design only</span>（中断中） |

| Detail | 説明 |
| --- | --- |
| — | 上の表にない実装済みの機能は，<span class="status status--mock">Mock only</span> として扱います． |

## Writing a label { #usage }

| Detail | 説明 |
| --- | --- |
| — | `<span class="status status--verified">Hardware-verified</span>`<br>`<span class="status status--mock">Mock only</span>`<br>`<span class="status status--dev">In development</span>`<br>`<span class="status status--design">Design only</span>` |
