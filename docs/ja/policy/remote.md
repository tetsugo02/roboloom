# Policy server <span class="status status--mock">Mock only</span>

方策を，roboloomとは別のprocess・別の環境で動かす方法です．keyの一覧は [方策の設定](../reference/configuration/policy.md#backend)，commandは [CLI](../reference/cli.md#serve-policy) にあります．

## Running the policy in another process { #running-the-policy-in-another-process }

方策を読み込む場所は2通りあり，方策のYAMLの `backend` で選びます．方策の書き方（`bind`，`reset`，`infer`，`options`）はどちらも同じです．

| `backend` | 方策を読み込むprocess | 使う場面 |
| --- | --- | --- |
| `process`（既定） | 方策node自身 | 方策の依存関係がroboloomの環境に入る．serverの起動が要らない |
| `server` | 別に起動した方策server | 依存関係が入らないmodel（torchの版が違うなど），別のmachineで動かすmodel |

```yaml
# nodes/policy.yaml
factory: my_lab.policies:load        # the policy itself, with either backend
kwargs: {checkpoint: "..."}
backend: server                      # left out: process
server: {address: "127.0.0.1:18765"} # read only with backend: server
```

`backend: server` では，方策nodeは `factory` を読み込まず，`server.address` へつなぎます．serverは同じYAMLから `factory`，`kwargs`，`server.address` を読んで起動します．

## Starting the server { #starting-the-server }

```bash
# where the model lives: its own environment, with roboloom installed without extras
export ROBOLOOM_POLICY_AUTHKEY=some-shared-secret
uv run roboloom serve-policy --experiment configs/roboloom/drawer.yaml   # the experiment's policy
# from a policy YAML: roboloom serve-policy --from .roboloom/rakuda2/nodes/policy.yaml
# without roboloom's command line: python -m roboloom.policy.remote --from <the same file>
# without the YAML: roboloom serve-policy my_lab.policies:load --kwargs '{"checkpoint": "..."}'
```

| `server` のkey | 意味 |
| --- | --- |
| `address` | `host:port`（既定 `127.0.0.1:18765`） |
| `timeout_s` | `infer` 1回の上限（既定30秒） |
| `connect_timeout_s` | serverの起動を待つ上限（既定30秒） |
| `authkey_env` | 秘密の文字列を読む環境変数（既定 `ROBOLOOM_POLICY_AUTHKEY`）．roboloomを動かす環境にも同じ値が要る |

- `factory` のmoduleと `kwargs` の相対pathは，serverを起動したdirectoryと環境で解決します．
- `--experiment` は，実験fileと，それが [`extends`](../reference/configuration/index.md#experiment-extends) で指すfileを読みます．未知のkeyと，実験fileでは変えられないもの（`followers.*`，recorderの `max_age_ms`）は，起動するときと同じく拒否します．別の計算機で動かすときは，すべてのfileを写します．
- `backend: server` では `roboloom infer --policy`・`--policy-kwargs` と [`load_policy`](run.md#load-policy) は使えません（方策を読み込むのはserverです）．別の方策を動かすには，その方策で [serverを起動し直します](#restart)．
- `factory: roboloom.policy.remote:connect` と `kwargs: {address: ...}` を直接書く以前の形も動きます．

## How the server behaves { #behavior }

- serverはmodelを1回だけ読み込み，方策nodeを1つずつ相手にします．episodeやsessionをまたいで使えます．`roboloom infer` より先に起動してください．nodeは `connect_timeout_s`（30秒）まで待ちます．1つを相手にしている間につないできた2つ目のnodeには，待たせずに，使用中であること（`the policy server is serving another policy node`）を返します．
- `timeout_s` 以内に答えがない呼び出しは，そのepisodeを失敗させます（`TimeoutError`）．あとから届いたその答えは捨てます．呼び出しには番号が付いていて，同じ番号の答えだけを受け取ります．
- server側に要るのは，numpyとextraなしのroboloomだけです（LeRobotも，roboloomが入れるtorchも要りません）．
- 方策が出した例外は，同じprocessの方策と同じく，controllerの行に出ます（[失敗したとき](custom.md#failures)）．
- 共有する秘密の文字列で両側を認証します．通信は暗号化しません．addressはloopbackか，信頼できるnetworkにしてください．messageはJSONのheaderと配列の生のbyte列です（pickleは使いません）．
- [`observation["timing"]`](custom.md#timing) は，serverの方策にも同じ形で渡ります．時刻はrobotを動かしている計算機のものです．serverの時計とは比べないでください．
- network越しでは，`infer` のたびに観測を送ります（480×640の画像1枚で約0.9 MB，`observation_history` の枚数分）．

## Restarting the server during a run { #restart }

<span class="status status--mock">Mock only</span>

方策のcodeを直すときや，別のcheckpointに替えるときは，serverだけを起動し直します．動いているdataflowは，そのserverへつなぎ直します．

| serverが終わったとき | dataflowの動き |
| --- | --- |
| episodeとepisodeの間 | controllerはすぐに `disconnected` になり，行にaddressが出る．`start` は断る．`teleop`，`home`，`save`，`discard` は使える |
| episodeの途中 | `infer` が例外を出したときと同じく，そのepisodeは失敗する．つなぎ直すのは，`stop` か `discard` でepisodeを終えてから |

1. 前と同じようにserverを起動します．方策nodeは，約1秒ごとに接続を試します．
2. nodeは `options()` を聞き，`bind` を呼び直します．controllerは `ready` になり，行には次の `start` まで方策の `describe()` の結果が出ます．そこで目当ての方策か確かめてください．設定が同じなら，重みが違う方策も受け入れます．
3. 方策がこの起動に合わなければ，controllerは `failed` になり，理由を出します．設定が変わったときは，前と今の値も出します．`observation_history`，`hold`，`action_horizon`，`timing`，hookのeventのどれかが違うときと，`bind` が例外を出したときです．合う方策でserverを起動し直すか，dataflowを起動し直してください．

- 方策node側のhook（`hooks:`）はそのまま残ります．方策自身のhookはserverにあるので，serverと一緒に始めからになります．
- `infer --plain` は，episodeの前に最長60秒serverを待ちます．episodeが失敗すると終わります．
- 計算機の電源やnetworkが落ちても，接続は切れたことになりません．気づくのは次の呼び出しで，`timeout_s` を過ぎたときです（`TimeoutError`）．計算機が戻ったあと，つなぎ直す前に `start` がもう1回失敗することがあります．networkが落ちたあとは，serverが古い接続を別の方策nodeとみなすことがあります．そのときはserverを起動し直してください．

## Hook capabilities { #hooks }

<span class="status status--mock">Mock only</span>

connect 時の `capabilities` は `{"protocol": 2, "events": [...], "step_hooks": [...], "describe": true}` を返します．call を拒否する古い server は event を提供しません．空でない `step_hooks` は load を拒否します．`hooks:` の local factory に移すか `backend: process` にします．空でない `writes`，`record`，`requests` のどれかを持つ `from: policy` と `backend: server` の組み合わせは configuration load 時に拒否します．server の hook には event が届くだけで，command の変更も [session への要求](hooks.md#requests)もできません．

serverが `describe` に対応している場合，nodeは `bind` の後に方策の任意の `describe()` の結果を取得します．古いserverでも推論でき，episodeの記録にはserverの接続設定が残ります．<span class="status status--mock">Mock only</span> [記録される方策のmetadata](run.md#policy-metadata)

`RemotePolicy.hooks()` は lifecycle-only の `RemoteEvents` hook を提供し，inference と同じ call lock の下で `{"type": event.kind, **asdict(event)}` を，`episode_id` を除いて送ります．server は policy の hook に dispatch します．その handler の例外は，traceback が server の terminal に出るだけで，`hook_errors` には数えません．数えるのは，event を送れなかったときだけです．step hook とその observation は policy teleop 中も local node に残します．[hooks](hooks.md) と [threading](../explanation/hooks.md#threading) を参照してください．
