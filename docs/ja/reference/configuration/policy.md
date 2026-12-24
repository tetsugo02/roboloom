# The policy controller (policy)

| Scope | 説明 |
| --- | --- |
| `type: policy` | 全 follower を configuration 順に動かす．[Common controller keys](controllers.md#common)，[policy の実行](../../policy/index.md) |

## Loading the policy { #loading }

| Key | Type | Default | Unit | 説明 |
| --- | --- | --- | --- | --- |
| `factory` | text | `required` | — | policy を返す module:callable．Installed package，robot directory の順 |
| `kwargs` | mapping | `{}` | — | factory の引数 |

## Where it runs (backend) { #backend }

| Key | Type | Default | Unit | 説明 |
| --- | --- | --- | --- | --- |
| `backend` | text | `process` | — | process は node 内で load，server は remote inference（mock only） |
| `server` | mapping | `{}` | — | 以下の接続設定．[remote guide](../../policy/remote.md) |
| `server.address` | text | `127.0.0.1:18765` | — | server の host:port |
| `server.authkey_env` | text | `ROBOLOOM_POLICY_AUTHKEY` | — | Shared secret の環境変数名 |
| `server.timeout_s` | number | `30` | s | call の timeout |
| `server.connect_timeout_s` | number | `30` | s | 起動時に接続を待つ時間 |

| 方策のstatus | 意味 |
| --- | --- |
| `state: disconnected` | serverとの接続が切れた．nodeはepisodeの外でつなぎ直し，その間は `start` を断る．`error` にaddressが入る．[serverの起動し直し](../../policy/remote.md#restart) <span class="status status--mock">Mock only</span> |
| `reconnected` | つなぎ直したあと，次の `start` まで．serverの方策の `describe()` の結果．<span class="status status--mock">Mock only</span> |

## Observation and action { #observation-and-action }

| Key | Type | Default | Unit | 説明 |
| --- | --- | --- | --- | --- |
| `observe` | list[text] | `[]` | — | input/sensor source．follower state は常に含む |
| `rate_hz` | number | `required` | Hz | policy の action rate．training rate に合わせる |
| `action_horizon` | integer | `1` | actions | 各 chunk から使う action 数 |
| `max_speed` | mapping | `required` | follower unit/s | follower ごとの正の speed |
| `observation_history` | integer | `1` | frames | infer の observation[history] に N frame と直前の sent action |
| `hold` | list[text] | `[]` | — | hook の前にこれらの follower.joint target を置換．claim した hook は変更できる |
| `home` | mapping | `—` | — | Saved pose。[Home](control.md#home) |

## Inference (inference) { #inference }

| Key | Type | Default | Unit | 説明 |
| --- | --- | --- | --- | --- |
| `inference` | text | `sync` | — | sync または async（mock only）．[Guide](../../policy/async.md#asynchronous-inference) |
| `replan_at` | auto or integer | `auto` | actions | async replan の queue threshold．auto は horizon の半分，上限 horizon - 1 |

| 方策のstatus | 意味 |
| --- | --- |
| `slow_inference` | 直近の同期推論が，観測する入力・sensorの最小の `max_age_ms` より長くかかった．推論時間と上限を決めるsourceを表示する．<span class="status status--mock">Mock only</span> |
| `stale_drops` | 現在のepisodeで観測が古くなり，途中で破棄したchunkの数．補間の途中で破棄したchunkも数える．破棄後はepisodeの実行中に警告を表示する．<span class="status status--mock">Mock only</span> |
| 同期推論の観測 | 新しい推論の開始には新しいsampleが必要．同期推論のchunkを実行するときは，sourceごとに，推論終了後に取得されたsampleが届くまで，推論で受信できなかった時間を経過から引く．更新が止まったsourceは推論終了から最長 `max_age_ms` で期限に達する．[新しい観測](../../policy/custom.md#hold) <span class="status status--mock">Mock only</span> |

## Interpolation { #interpolation }

| Key | Type | Default | Unit | 説明 |
| --- | --- | --- | --- | --- |
| `interpolation_multiplier` | auto or integer | `auto` | — | command は rate_hz × N．整数 Hz で最も遅い follower の control_hz 以下．auto は最大の N |
| `interpolation` | text | `linear` | — | linear または pchip．[Guide](../../policy/async.md#interpolation) |

## teleop { #teleop }

| Key | Type | Default | Unit | 説明 |
| --- | --- | --- | --- | --- |
| `teleop` | list[path] | `—` | — | この file からの相対 path の joint-controller YAML．全 follower を各 1 回担当．feedback は不可．[Intervention](../../policy/intervention.md#teleop) |
| `teleop_hold` | bool | `false` | — | 方策の `hold` にある関節を teleop 開始時の follower target に保つ．`true` には `teleop` が必要．[保持する関節](../../policy/intervention.md#teleop-hold) <span class="status status--mock">Mock only</span> |
| `teleop_sync` | mapping | 省略（無効） | — | [pickup 前に leader を同期](../../policy/intervention.md#teleop-sync)．`teleop` と駆動できる関節入力の leader が必要 <span class="status status--mock">Mock only</span> |
| `teleop_sync.max_speed` | 正の数値 | 必須 | leader の単位/s | leader の同期軌道の最高速度 <span class="status status--mock">Mock only</span> |
| `teleop_sync.settle_tolerance` | 正の数値 | 必須 | follower の単位 | settle 判定で許容する，変換後の leader の値と follower の保持目標の差 <span class="status status--mock">Mock only</span> |
| `teleop_sync.timeout_s` | 正の数値 | 必須 | s | settle を待つ上限．許容差内にいる間は進行中の hold を継続 <span class="status status--mock">Mock only</span> |
| `teleop_sync.settle_s` | 0 以上の有限な数値 | `0.3` | s | 同期対象の全関節が許容差内にとどまる時間 <span class="status status--mock">Mock only</span> |
| `teleop_sync.hold_s` | 0 以上の有限な数値 | `0` | s | settle 後に保持する時間．許容差を外れると settle と hold をやり直す <span class="status status--mock">Mock only</span> |
| `teleop_sync.release_s` | 0 以上の有限な数値 | `0` | s | 通常の解放時に電流制御の同期 spring の力を弱める時間 <span class="status status--mock">Mock only</span> |
| `teleop_sync.leader` | mapping | `{}` | — | leader の入力が検証する option <span class="status status--mock">Mock only</span> |
| `teleop_sync.leader.kp_mA_per_count` | 正の数値 | group の `homing` の gain | mA/count | 電流制御の同期 spring の gain を上書き．`leader.max_mA` と一緒に設定 <span class="status status--mock">Mock only</span> |
| `teleop_sync.leader.max_mA` | 正の数値 | group の `homing` の上限 | mA | 電流制御の同期 spring の電流上限を上書き．`leader.kp_mA_per_count` と一緒に設定．合計は group の `max_current_mA` で制限 <span class="status status--mock">Mock only</span> |
| `teleop_sync.leader.kd_mA_per_count_s` | 0 以上の有限な数値 | `0` | mA/(count/s) | 目標速度と実測速度の差に基づく，電流制御の同期 spring の damping <span class="status status--mock">Mock only</span> |
| `teleop_sync.leader.triggers` | bool | `false` | — | 対応する戻り spring の rest を同期し，settle の判定に含める．teleop の joint controller ごとに `teleop_hold` の対象外の戻り spring 関節が 1 つ以上必要 <span class="status status--mock">Mock only</span> |

## Hooks { #hooks }

| Key | Type | Default | Unit | 説明 |
| --- | --- | --- | --- | --- |
| `hooks` | list[mapping] | `[]` | — | mock only．policy controller だけ．YAML 順．[How-to](../../policy/hooks.md)，[execution](../../explanation/hooks.md)．`config.yaml` の `hooks` は別のもので，[episodeのhook](hooks.md) を指定する |
| `hooks[].factory` | text | `—` | — | module:callable．factory と from のいずれか 1 つ |
| `hooks[].from` | text | `—` | — | policy のみ，最大 1 回．policy が提供する hook の writes と requests に必須 |
| `hooks[].kwargs` | mapping | `{}` | — | factory 引数．from と併用不可 |
| `hooks[].writes` | list[text] | `[]` | — | 有効で重複のない follower.joint name．全 declared write を含む limit．空でなければ action.filtered を追加 |
| `hooks[].sources` | list[text] | `requirements.sources` | — | declared policy/teleop の subset．狭めることだけ可．teleop は teleop: が必要 |
| `hooks[].on_error` | text | `requirements or fail/pass` | — | fail は episode failure，hold は writable entry を held にする，pass は変更なし．writing の default は fail，observe-only は pass |
| `hooks[].budget_ms` | number | `requirements or 500 / rate_hz` | ms | 正の有限値．step は測定だけで，超過を warning/count．teleop 中の既定値は，測った input period の半分．ControlChanged と PolicyRestarted では，この hook を最大で [この値の 10 倍](../../explanation/hooks.md#threading) 待つ |
| `hooks[].name` | text | `Class:index` | — | 空でない log/stats 用の name．record があれば必須 |
| `hooks[].record` <span class="status status--mock">Mock only</span> | mapping | `{}` | — | note の名前 → `float32` か `int64`，最大 16 個．それぞれが dataset の column `hook.<name>.<note>` になり，`hook.<name>.valid` も加わる（[Record what a hook noted](../../policy/hooks.md#record)） |
| `hooks[].requests` <span class="status status--mock">Mock only</span> | list[text] | `[]` | — | hook が session に要求できること：`teleop`，`stop`（[引き継ぐ・episode を終える](../../policy/hooks.md#requests)）．`teleop` には `teleop:` が必要で，`teleop_sync` と一緒なら拒否 |

## Load rules { #load-rules }

| Rule | 動作 |
| --- | --- |
| `options()` | policy の observation_history，hold，action_horizon が YAML より優先．`timing` には YAML の key がない（[観測の時刻](../../policy/custom.md#timing)） |
| `--policy / --policy-kwargs` | factory/kwargs の置換は process backend のみ |
| `stale observation` | pop/step を止め follower を hold．回復後 reset と PolicyRestarted(stale_recovered) |
| `from: policy` | writing hook に slot と writes limit が必須．slot がない observe-only contribution は先頭 |
| `backend: server` | `from: policy` と空でない writes，record，requests の組み合わせは拒否．step hook は local |
| `overlap` | 許可し，load 時に log．後の hook が優先 |
| `API` | HOOKS_API = 1．より新しい requirements は拒否 |

## Example { #example }

| Example | Link |
| --- | --- |
| Policy factory and local release gate | [Hooks](../../policy/hooks.md#configure) |
