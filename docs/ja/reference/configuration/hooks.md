# episodeのhook（hooks）

<span class="status status--mock">模擬のみ</span>

| 項目 | 説明 |
| --- | --- |
| 範囲 | どのcontrollerでも，episodeごとのeventを自作のclassに渡す，任意の `hooks` service node（[状態ラベル](../status-labels.md)） |
| 使い方と背景 | [episodeのhook](../../data/episode-hooks.md)，[episodeのhookが動く場所](../../explanation/hooks.md#episode-hooks) |
| 別のもの | [policy controller](policy.md#hooks) の `hooks:`．こちらは指令を変えられる |

## 有効にする方法とnode file { #enabling }

| 項目 | 値 | 補足 |
| --- | --- | --- |
| 最上位のkey | `hooks: nodes/hooks.yaml` | `config.yaml` に書く．`set: {hooks: null}` のoptionで無効にできる |
| 起動option | `options.<name>.set: {hooks: nodes/hooks.yaml}` | 記録するfeatureは変わらないので，`dataset` の名前は要らない |
| 継承と模擬の値 | `extends`，`without`，`mock.yaml` | ほかのnode fileと同じ |
| 予約されたnode名 | `hooks` | このserviceを使う設定だけ |
| keyがないとき，リストが空のとき | — | nodeは起動しない．dataflowはkeyがないときと同じ |

## nodeのkey { #keys }

| key | 型 | 既定値 | 単位 | 補足 |
| --- | --- | --- | --- | --- |
| `hooks` | list[mapping] | 必須 | — | hookのリスト．hookごとにthreadを持つ |
| `hooks[].factory` | 文字列 | 必須 | — | `module:callable`．installしたpackageかrobotのdirectoryからimportする |
| `hooks[].kwargs` | mapping | `{}` | — | factoryの引数 |
| `hooks[].name` | 文字列 | `Class:index` | — | 画面と，開始を断る理由に出る名前．重複できない |
| `hooks[].check_start` | 真偽 | `false` | — | 開始のたびにhookの `check_start` に尋ね，答えを待つ．このmethodがないhookは拒否する |
| `hooks[].timeout_s` | 数 | `5` | s | 開始がこのhookを待つ最長の時間．`check_start: true` が必要 |
| `hooks[].requests` <span class="status status--mock">模擬のみ</span> | list[文字列] | `[]` | — | hookがsessionに要求できること：`stop`，`teleop`（[episodeを終える](../../data/episode-hooks.md#requests)）．方策に `teleop_sync` がある設定では，`teleop` を拒否する |

`from`，`writes`，`sources`，`on_error`，`budget_ms`，`record` は方策のhookのkeyなので，ここでは拒否します．`step` を持つhookも，呼ばれることがないので拒否します．

## method { #methods }

| method | 呼ばれるとき | 補足 |
| --- | --- | --- |
| `connect(link)` | 読み込みのとき | `Hook` は [`HookLink`](../python-api/policy.md#hooks) を `self.link` に入れる |
| `bind(spec)` | 読み込みのとき，`connect` のあと | 記録するactionの `names` と `units`，`dataset_fps`．観測とsourceはない |
| `check_start(event)` | 開始の前（`check_start: true` のとき） | Noneか，開始しない理由を返す |
| `on_event(event)` | eventごと | `Hook` は `on_<event>` を呼ぶ |
| `close()` | 最後のeventのあと | recorderが終わってから最長10秒 |

## 状態の項目 { #status }

| 項目 | 値 | 意味 |
| --- | --- | --- |
| `state` | `loading`，`ready`，`failed` | `ready` 以外では開始を断る |
| `error` | 文字列 | hookを読み込めなかった理由 |
| `hooks.<name>.errors`，`.last_error` | 回数，文字列 | 起動してからのhookの例外 |
| `hooks.<name>.queued` | 件数 | まだ処理していないevent |
| `log` | path | tracebackの入った `hooks.log`．errorのあとに出る |
