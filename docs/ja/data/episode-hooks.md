# episodeのhook

<span class="status status--mock">模擬のみ</span>

episodeのhookは，episodeの開始・終了・保存・破棄・保存の失敗を受け取る，自作のPython classです．知らせるのはcontrollerではなくsessionなので，収集でも推論でも同じclassが動きます．合図を出す，通知を送る，episodeの条件を残す，robotが動く前に点検する，といった用途に使います．

方策の指令を変えたいときは，[policy nodeのhook](../policy/hooks.md) を使います．episodeのhookには，観測も指令も渡りません．

## 1. hookを書く { #write }

fileは，robotの設定の隣か，installしたpackageに置きます．methodは，使うものだけを定義します．`link` と `connect` は `Hook` の [予約名](../policy/hooks.md#requests) です．自分の属性やmethodには別の名前を付けます．

```python
# .roboloom/<robot>/bench.py
import getpass
from pathlib import Path

from roboloom.hooks import EpisodeSaved, EpisodeStarting, Hook


class Bench(Hook):
    def __init__(self, notice: str):
        self.notice = Path(notice)

    def check_start(self, event: EpisodeStarting) -> str | None:
        if self.notice.exists():
            return f"the bench is blocked: {self.notice.read_text().strip()}"
        self.link.record(operator=getpass.getuser())
        return None

    def on_episode_saved(self, event: EpisodeSaved) -> None:
        for warning in event.warnings:
            self.link.notify(f"episode {event.episode_index}: {warning}", "warn")
```

## 2. 設定に書く { #configure }

```yaml
# .roboloom/<robot>/nodes/hooks.yaml
hooks:
  - factory: bench:Bench
    kwargs: {notice: /tmp/bench_blocked.txt}
    name: bench
    check_start: true
    timeout_s: 5
```

```yaml
# .roboloom/<robot>/config.yaml
hooks: nodes/hooks.yaml
```

起動のときに選びたい場合は，代わりに [起動option](../reference/configuration/index.md#launch-options) に `set: {hooks: nodes/hooks.yaml}` と書きます．実験fileからは，そのoptionを通して有効にします．すべてのkeyは [設定の表](../reference/configuration/hooks.md) にあります．

このfileの内容は，[datasetに残す設定](recording.md#metadata) にも入ります．tokenやwebhookのURLは `kwargs` に書かず，hookの中で環境変数から読みます．

## 3. 届くeventを知る { #events }

```mermaid
flowchart LR
    C["check_start<br/>(only with check_start: true)"] --> S[episode_started]
    S --> E[episode_ended]
    E --> V[episode_saved]
    E --> F[episode_save_failed]
    E --> D[episode_discarded]
```

- `Hook` は，`on_episode_saved` のように `on_<event>` を呼びます．各eventの項目は [Python API](../reference/python-api/policy.md#hooks) にあります．
- `episode_started` のあとには `episode_ended` が1回届き，続いて最後の3つのうちちょうど1つが届きます．
- 裏で保存する設定では，`episode_saved` が次の `episode_started` よりあとに届くことがあります．どのepisodeのeventかは `episode_id` で見分けます．
- `episode_discarded` には `reason` があります．[途中で終わった回](recording.md#aborted-runs) では，その回の `ended`（`estop`，`fault`，`policy`，`controller`，`node`，`interrupt`）が入り，`node` と `error` も付きます．それ以外は `discarded`（自分かscriptが破棄した，または開いたままsessionを閉じた）か，`shutdown`（開いたままdataflowに `quit` が送られた，または操作者のprocessがなくなった）です．
- 前の実行が保存せずに残したepisodeでは，`episode_saved` か `episode_save_failed` だけが届きます．`episode_id` はNoneです．

hookは，専用のprocessの中の，hookごとのthreadで動きます．処理が遅くても，例外が起きても，episodeは止まりません．errorは数えて画面に出し，tracebackは `hooks.log` に残します．最後のepisodeのあと，hookが処理を終えるまで最長10秒待ちます．

## 4. 開始を断る { #check-start }

`check_start: true` を付けると，sessionは自分の検査を終えたあと，robotへ何も送らないうちにhookへ尋ねます．

| `check_start` の動作 | 結果 |
| --- | --- |
| `None` を返す | どのnodeもまだ準備できていれば，episodeが始まる |
| 文字列を返す | その文字列を理由として，開始を断る |
| 例外を出す，または `timeout_s` を超える | 開始を断る |

- 答えを待つ間，開始はrobotにも方策にも届きません．robotは止まったままか，すでに始めていたteleoperationに追従し続けます．`save` 以外の新しいcommandが届くと，待っていた開始は取り消されます．操作画面では，Emergency stopとQuitがそれに当たります．
- `event.status` に，すべてのnodeの最新の [状態](../reference/operator-screen.md) が入っています（周期，mode，diskの空きなど）．画像は入っていません．
- 同じhookが前のeventをまだ処理していると，点検はそのあとになり，その時間も `timeout_s` に含まれます．時間のかかる処理は，自分のthreadに任せます．

## 5. 記録に値を足す { #record }

`self.link.record(name=value, ...)` は，[episodeごとの記録](recording.md#episode-records) の `fields` に，名前の付いた値を足します．値は文字列，有限の数，真偽です．

- 値は，処理しているeventのepisodeに付きます．自分のthreadから呼ぶときは，`record(episode_id, name=value)` のようにidを渡します．
- 保存のときに渡した値と名前が同じなら，保存のときの値が優先されます．
- 保存のあとにhookが足した値は，別の行として追記されます．成否と，それを付けた時刻は変わりません．保存のあとに `roboloom label` で変えた値は，操作者が決めたまま残ります．
- 破棄したepisodeには記録がありません．途中で終わった回では，破棄の前に足した値が残ります．
- `record` は続けて何度も呼べます．ただし，休みなく呼び続けるloopでは，値が知らせなしに失われることがあります．1つのepisodeの値は，experimentの `fields` と保存のときに渡した値も合わせて，JSONで2048 byteまでです．1回の呼び出しだけでこれを超えると `ValueError` になります．値は記録した順に1つずつ残し，入らない値は名前を知らせます．すべての名前は `session.log` にあります．episodeの保存には影響しません．`name=None` は値を取り消し，その分の空きを作ります．
- 保存のときに渡した値とhookの値が合わせて入らなければ，渡した値だけを残して知らせます．

## 6. 操作者に知らせる・episodeを終える { #requests }

`self.link.notify(text, level)` は，操作者に1行を見せます．[`bell: true`](../reference/operator-screen.md#bell) なら，bellも鳴ります．

<span class="status status--mock">模擬のみ</span> YAMLのentryに `requests: [stop]` を付けると，hookは実行中のepisodeを終えられます．たとえば，自分のsensorを見張るthreadから `self.link.request("stop", "the door is open")` を呼びます．threadからの要求は，そのとき実行中のepisodeに効きます．hookが前のepisodeのeventをまだ処理している間も同じです．episodeは，時間が来たときと同じように，保存するか，操作者の判断を待ちます．`requests: [teleop]` を付けた `self.link.request("teleop", reason)` は，方策のepisodeをleaderに引き継ぎます．収集では初めからleaderが動かしているので，断ります．細かい決まりは [方策のhook](../policy/hooks.md#requests) と同じです．

## 7. robotなしで試す { #verify }

1. `roboloom validate <robot> --mock` で，fileを確かめ，hookをimportします．
2. `roboloom record <robot> --mock --task "test" --seconds 3 --episodes 2 --plain` で動かします．
3. datasetの `meta/roboloom_episodes.jsonl` で `fields` を確かめます．

## hookを読み込めないとき { #load-failure }

`Start` を断り，理由を表示します．tracebackは `hooks.log` にあります．hookなしで記録を続けると，点検や値が抜けたことに気づけないからです．`InProcessSession` が `hooks:` のある設定を拒否するのも，同じ理由です．
