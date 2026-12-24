# Hooks in the control loop

<span class="status status--mock">Mock only</span>

policy node の hook の `step` は，次の図のように control loop の中で動きます．[episodeのhook](#episode-hooks) は，loop の外の，専用の process で動きます．使い分けは [Hooks](../policy/hooks.md) にあります．

```mermaid
flowchart TD
    Q[queue.popleft: one action period] --> H[hold substitution]
    H --> C[local HookChain in YAML order]
    C --> V[shape + finite + write claims]
    V --> P[pchip lookahead: changed entries use filtered values]
    P --> I[interpolator]
    T[teleop input] --> A[pickup + alignment]
    A --> C2[local HookChain: follower slice, chunk None]
    I --> M[max_speed]
    C2 --> M
    M --> CMD[command: filtered flag]
    CMD --> S[FollowerSafety]
    S --> R[recorder: action.filtered OR per row]
    C -. declared notes .-> R
    C2 -. declared notes .-> R
```

## Placement and safety { #placement }

node は先に hold を置換し，hook に完全で有限な target を渡します．hook は直前の output を受け取り，shape，finite，effective writes 外の bit-identical を毎回検査します．held joint を変える場合も明示的な write claim が必要です．writes の重なりは load 時に log へ出し，後の hook が優先します．shield は最後に置きます．

policy step は pop した action に 1 回だけ実行し，lookahead action には実行しません．変えた entry の lookahead は filtered value にそろえ，拒否した値に向かう pchip slope を避けます．interpolation 中の tick にもその周期の follower 別 filtered flag を渡します．`max_speed`，command deadline，FollowerSafety はその後も適用されます．

policy node 内の teleop step は pickup/alignment の後，joint controller の speed limit の前です．context の names はその follower だけで，`chunk` は None です．[`teleop_hold`](../policy/intervention.md#teleop-hold) を使うと，保持する joint は hook の後に保持値へ戻ります．他の joint controller の seam は無効です．follower effort signal，one-follower controller，input-side current law は置き換えず，将来の effort feedback の経路を残しています．

## Local execution and observations { #local }

inference が remote でも step は local control thread で実行します．action period ごとに画像や action を server に送ると，control latency が network と inference の latency に依存するためです．remote protocol 2 で event capability を確認し，server が step hook を提供したら local factory または `backend: process` を案内して拒否します．古い server は event を提供しません．

bind 時に declare した observation key を，対応する source の feature または joined part に結び付けます．observation を読むと周期内で 1 回だけ lazy builder を呼び，source ごとの値を cache します．inference/history 用の full observation がある周期は再利用します．undeclared key は `observe` を含む KeyError です．hook 用に undeclared image を decode しません．array は read-only snapshot です．observe-only hook は writes を宣言しません．YAML は sources を狭めることだけができ，全ての declared write を含む必要があります．

## Threading and barriers { #threading }

event 対応 hook ごとに worker と ordered queue を持ちます．同じ hook の step，event，close は同時に実行されません．EpisodeStarted，ControlChanged，PolicyRestarted は step を持つ hook にだけ barrier です．start は最大 60 s，他の barrier は最大 `budget_ms * 10`，default では 5000 / rate_hz ms（10 Hz で 500 ms）待ちます．event-only hook は control を待たせません．前の EpisodeEnded の処理が続いているときなど，60 s を超えた start は，on_error に関係なく拒否します．他の barrier の timeout は on_error に従います．

step を持つ hook はすべて同時に待ち，待つ時間はそれぞれの `budget_ms` の 10 倍までです．時間は足し合わされず，そのうち最も長いものが，1 つの event で待つ時間の上限になります．

| 動かす側の切り替え | event | 待つ時間の上限（10 Hz，default の budget） |
| --- | --- | --- |
| takeover | ControlChanged | 500 ms |
| handback | ControlChanged，続けて PolicyRestarted | 1000 ms |
| stale observation からの回復 | PolicyRestarted | 500 ms |

待つ間，follower は hold します．policy node は command を受け取らず，新しい status も出しません．そのため，`teleop` の直後に送った `policy` は，`the policy is already driving` と断られることがあります．この 2 つの event の handler は短くし，時間のかかる処理は自分の thread に渡してください．

handback で待つ間，画面にはまだ leader が動かす側として表示されます．このとき `t` を押しても，`policy` をもう一度送るだけで，takeover は始まりません．動かす側の表示が変わってから，もう一度押してください．ESTOP はいつでも効きます．

EpisodeEnded は control を待たせず queue に入れます．worker は先にその episode の orphaned inference を待ちます（SETTLE_S，最大 10 s）．次の start barrier は同じ queue の end event の後に入ります．shutdown では running episode を reason shutdown で終え，worker を最大 60 s drain して close します．drain 中の worker は終了後に close し，handler と close を同時実行しません．event handler の例外は traceback を log に記録し，その event が属する episode の `hook_errors` に数えます．on_error には渡さず，episode を失敗させません．

policy 自身の hook と async `infer` が共有する state は hook worker の lock の対象外です．共有 state は独自の lock で保護してください．step の measured budget の default は `500 / rate_hz` ms，つまり行動の周期の半分です（teleop では，測った input period の半分）．超過は count と warning だけで，Python を中断しません．

## Recorded notes { #record }

<span class="status status--mock">Mock only</span>

[`record`](../policy/hooks.md#record) の column は，`action.filtered` と同じく YAML だけで決まります．recorder は hook を import しません．policy node は，宣言された note を，その step から作った command の sequence number と一緒に，command の後に専用の output で送ります．recorder は行ごとに，記録する command の note を探します．そのため，action の間の補間中でも，command が捨てられたときでも，行にはその行の command の note が入ります．recorder に間に合わなかった note の行は `valid` が 0 になり，別の step の値を使うことはありません．command と follower の動作は変わりません．

## Requests { #requests }

<span class="status status--mock">Mock only</span>

```mermaid
sequenceDiagram
    participant H as Hook
    participant S as Session node
    participant P as Policy node
    participant O as 操作画面か Session
    H->>S: teleop / stop（要求した時刻つき）
    Note over S: 先に操作者の command を読む
    alt ESTOP の後，episode の終わった後，より新しい command がある
        S-->>O: 断った理由
    else teleop
        S->>P: 操作者のものと同じ teleop
        S-->>O: 引き継がせた hook と理由
    else stop
        S-->>O: 要求した hook と理由
        O->>S: stop，続けて保存か破棄
    end
```

[要求](../policy/hooks.md#requests)が，hook の中から controller の状態を直接変えることはありません．要求は message になり，その周期の command の後に node の loop が送ります．判断するのは session node です．操作者の command をすべて順番に見ているのは，この node だけだからです．要求を受け取った後にもう一度操作者の command を読むので，先に出た command は先に効きます．同時なら操作者が優先です．episode が失敗した後に届いた hook の takeover は，policy node が捨てます．

stop は，episode を動かしている process に伝えます．時間を数え，保存し，成否を付けるのはその process です．session node が recorder を直接止めると，その process は，もう終わった episode を待ち続けます．別の端末から始めた episode（`roboloom session start`）だけは，そのような process がないので，session node が止めます．

policy が提供する hook は load するまで分からないので，この message の output はどの policy node にもあります．hook が何も言わなければ，何も送りません．

## episodeのhook { #episode-hooks }

<span class="status status--mock">Mock only</span>

```mermaid
flowchart LR
    CLI[operator screen or Session] -- commands --> SES[session node]
    SES -- control --> R[robot, policy, recorder]
    R -- reports, status --> SES
    SES -- "events, start?" --> H[hooks node: one thread per hook]
    H -- "answer, record, notify, request" --> SES
```

[設定](../data/episode-hooks.md) に書くhookは，制御loopの中にはありません．session nodeは，どのcontrollerが動かしていても，すべてのcommandとrecorderの返事を知っているので，eventはここで作ります．policy nodeは，保存の結果も，収集のことも知りません．自作のcodeをsession nodeの中で動かさないのは，このnodeがESTOPを中継するからです．

`check_start` の答えを待つ開始は，session nodeが持っています．その間もcommandを受け付けます．`save` 以外の新しいcommandが来たとき，操作者のprocessがなくなったとき，hooks nodeが答えないときは，待っていた開始を捨てます．答えが届いたら，すべてのnodeが準備できているかをもう一度確かめます．最後のepisodeは `quit` のあとに保存されるので，hooks nodeは `quit` では終わりません．保存に間に合わなかった値は，recorderが保存を知らせてから，session nodeが別のthreadで追記します．

## Lifecycle and failure { #lifecycle }

[`teleop_sync`](../policy/intervention.md#teleop-sync) では同期を始める時点で `ControlChanged(takeover)` を送ります．teleop の step hook は pickup から再開します．<span class="status status--mock">Mock only</span>

step は running episode 中だけです．takeover は ControlChanged(takeover) を送り，以後は effective sources に teleop を含む hook だけを実行します．handback は ControlChanged(handback)，PolicyRestarted(handback) の順です．stale observation では action を pop せず ObservationStale を 1 回送り，回復時は inference を reset して PolicyRestarted(stale_recovered) を送ります．FAULT/ESTOP の tick は command も step も実行しません．stop/discard/estop/release/failure/interruption/shutdown では EpisodeEnded を 1 回だけ送り，task，index，dataset root，時刻，step/command/intervention の数，filtered_steps を渡します．

writing hook の default は fail です．Episode を失敗させ follower は hold します．observe-only hook は pass が default です．明示的な hold はその周期だけ hook の writable entry を held target に置換し，pass は入力をそのまま通します．error は count し，hook ごとの最後の error を status（`hook_error`）に出します．置換値の判断は HookChain の 1 つの error-value function にまとめ，将来の failure policy を追加できるようにしています．V1 に fallback value や on_overrun はありません．Requirements の追加 field は default 付きにし，HOOKS_API は既存の意味を変える場合だけ上げます．新しい API を要求する hook は load 時に拒否します．
