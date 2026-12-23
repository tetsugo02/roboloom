# DIGIT

!!! note "状態：実機検証済み"
    <span class="status status--verified">実機検証済み</span> Rakuda2の実機で，左右のDIGITを含む収集を確かめています．

`DigitSensor` は触覚画像を取得します．LinuxではV4L2で機器を読みます（`backend: v4l2`．Linuxでの既定）．`backend: sdk` は `digit-interface` を使い，`digit` extraが必要です（[Installation](../get-started/installation.md)）．左右のsensorには異なるserial番号を設定します．

```yaml
type: digit
serial: SET_DIGIT_LEFT_SERIAL
name: left
resolution: QVGA
height: 320
width: 240
fps: 60
latest_frame: true
```

| `resolution` | `height` | `width` |
| --- | --- | --- |
| `QVGA` | 320 | 240 |
| `VGA` | 640 | 480 |

frameは転置済みです（`digit-interface.get_frame()` が返す向き）．そのため，設定の高さ・幅はこの順です．一般的なQVGA/VGAの幅・高さの表記から逆にしないでください．`fps` はSDKの当該解像度の対応値（QVGA：60か30，VGA：30か15）から選びます．非対応値は，`backend: sdk` では接続時に，`backend: v4l2` では設定の読み込み時に拒否されます．`backend: sdk` では，要求した `fps` は効きません（[Backend](#backend)）．

### Backend（`backend`） <span class="status status--verified">実機検証済み</span> { #backend }

`backend` はstreamの開き方を選びます．どちらも画像の向きは同じで，同じseam検査を通ります．

| `backend` | 開き方 | 設定 |
| --- | --- | --- |
| `sdk`（Linux以外での既定） | `digit-interface`（`digit` extra） | 要求するだけで確かめない．OpenCV 4.13はFFmpegで機器を開き，設定は黙って失敗する．`fps` の値にかかわらずQVGA 60 fpsで流れ，解像度・buffer・LEDの要求も効かない |
| `v4l2`（Linuxでの既定） | OpenCVのV4L2 backend．機器は `/sys/class/video4linux` から `serial` で探す | YUYV，`resolution` のstreamの大きさ，`fps` を設定して読み返す．違う値を返す機器は開くときに拒否する |

```yaml
type: digit
serial: SET_DIGIT_LEFT_SERIAL
backend: v4l2
resolution: QVGA
height: 320
width: 240
fps: 60          # QVGA: 60 or 30, VGA: 30 or 15
latest_frame: true
```

- `v4l2` では，設定した `fps` が実際のstreamのrateになります．`sdk` の記録は `fps` の値にかかわらず60 fpsで流れていました．そのため `fps: 30` の設定は，これからは30 fpsで流れます．1枚の転送は約15 msから約30 msに延びます．これまでのrateを保つには `fps: 60` にします．
- `v4l2` は `latest_frame: true`（既定）で使います．driverは4つのbufferを持つため，publicationの周期ごとに1枚読むだけでは遅れが溜まります．
- `v4l2` はbuffer数とLEDの明るさを機器の既定のままにします．`sdk` の経路でも実際は既定のままです．
- `name` は `sdk` だけが使います．`v4l2` は `digit-interface` をimportしません．
- Rakuda2で確かめました（DIGIT 2台，QVGA，Linux，OpenCV 4.13）．`v4l2` は60 fpsで355秒，30 fpsで308秒動かし，設定したrateで流れ，読み出しの失敗も開き直しもありませんでした．向きと明るさは `sdk` と同じです．VGAは未検証です．この1回ずつの記録では，[帯](#band) のあるframeは `sdk` が428秒で24枚（その前の170秒の記録では0枚），`v4l2` が663秒で1枚でした．回数が少なく，`v4l2` のほうが少ないとはまだ言えません．

取得画像はBGRからRGBへ変換されます．node名が `digit_left` / `digit_right` の場合，`observation.images.digit_left` / `observation.images.digit_right` に記録します．

DIGITのnodeごとに，`nodes/recorder.yaml` の `max_age_ms` の項目も必要です．[Sensors](index.md) の「Recorderの設定」を参照してください．

Rakuda2の対応構成と重力補償との併用方法は [機体ページ](../robots/rakuda2/index.md) にあります．

### 継ぎ目のある frame <span class="status status--mock">模擬のみ</span> { #row-seam }

DIGITのstreamはときどき，sensorの行の途中から始まるframeを返します．画像は行に沿ってずれており（roll），ほとんどの列が一度に大きく変わる継ぎ目の行（row seam）が1行あります．この状態はstreamを開き直すまで続きます．一時的な形では，別の場所の行の帯が1つのframeに貼り付けられます．原因は不明で，同じ症状が上流でも修正なしに報告されています（[digit-interface#10](https://github.com/facebookresearch/digit-interface/issues/10)，[digit-design#39](https://github.com/facebookresearch/digit-design/issues/39)）．

`seam_check`（既定 `true`）では，frameごとに，ほとんどの列が一度に大きく変わる行を1つ探し（`find_seam`），次に貼り付けられた行の帯を探します（`find_band`，[後述](#band)）：

```mermaid
flowchart LR
  A["frameを読む"] --> B{"row seam?"}
  B -- なし --> G{"帯?"}
  G -- なし --> C["sampleを送る<br/>直前のframeとして保持"]
  G -- あり --> H["frameを破棄<br/>帯の数を数える"]
  H --> A
  B -- あり --> D["frameを破棄<br/>連続seam数を数える"]
  D --> E{"recover_after 連続?"}
  E -- いいえ --> A
  E -- はい --> F["streamを閉じて開き直す<br/>warmup_frames frameを破棄"]
  F --> A
```

- seamのあるframeは破棄します：nodeはsampleを送りません．記録されたdatasetでは，その行は直前の有効なDIGIT画像を繰り返し，`observation.meta.<sensor>.valid` は 0 です（[Recorderの設定](index.md#recorder)）．
- seamのあるframeが `recover_after` 回連続すると，streamを閉じて開き直し，`warmup_frames` frameを破棄します（最初のopenでも同じ）．seamのないframeが来ると連続数は0に戻ります．帯のframeは連続数を増やしも戻しもしません．
- [最新frame配信](index.md#latest-frame) では，再接続を始めた時点で前のstreamのframeを配信対象から外します．
- 開き直しが5秒間失敗し続けると，nodeはerrorで停止します．
- `seam_check: false` は従来の動作です：すべてのframeを送り，seamは数えません．

| key | 既定値 | 意味 |
| --- | --- | --- |
| `seam_check` | `true` | frameごとのseam検査．`false` で従来の動作（破棄も開き直しもない） |
| `recover_after` | `3` | 開き直しを起こす連続seam数（1以上の整数） |
| `warmup_frames` | `10` | openのあとに破棄するframe数（0以上の整数） |

keyの一覧は [Configuration](../reference/configuration/sensors.md#digit) にあります．

操作画面のStatus tabでは，sensorの行に `seams N  recoveries M` が強調表示されます（どちらかが0でなくなると表示）．帯を破棄すると `bands N` も出ます．sensorのstatusには `seams`，`recoveries`，`seam_row`（最後のseamのnative行），`bands`，`read_errors` が入ります．

frameの読み出しが失敗したとき（`sdk` のbackendは，FFmpegがframeを拒否すると例外を出します）は，seamのあるframeと同じく破棄し，`read_errors` に数えます．`recover_after` 回続けて失敗すると，streamを開き直します．以前は，読み出しが1回失敗するとnodeが終了していました．この経路はfake deviceでのみ試験しています．

次の行は，nodeのstderrと，実行のlog directory（`dora.log` と同じ場所）の `digit.log` に出ます：

| いつ | 行 |
| --- | --- |
| 開き直しのたび | `<name>: row seam at <row>, reopening the DIGIT stream (recovery <n>)` |
| 最初に帯を破棄したとき．その後は10秒に1行まで | `<name>: dropped a frame with pasted rows: <n> native rows from <row> repeat the rows <shift> further on (bands <b>, seams <s>, recoveries <r>)` |
| 読み出しの失敗が続くときは最初の1回 | `<name>: frame read failed: <error> (read errors <n>)` |
| nodeの終了時（何か破棄していれば） | `<name>: closing; bands <b>, seams <s>, read errors <e>, recoveries <r>` |

`dora.log` に動作中のnodeのstderrが残るのは，nodeが失敗したときだけです．doraはそれを実行用の一時的なdataflow directoryに置き，終了時に消します．`digit.log` には，その実行の全てのDIGITの行がまとまって残ります．sensorごとの `<name>.log` にも同じ行が入ります．

ここまでの検証：しきい値は記録済みのRakuda2のDIGIT frame 36,524枚で選びました．rollしたframeと貼り付けられた帯をすべて検出し，seamのないframeは検出しません．開き直しの経路はfake deviceでのみ試験しています．実機で確かめるまで，この機能は模擬のみです．

#### 貼り付けられた行の帯 <span class="status status--verified">実機検証済み</span> { #band }

一時的な形では，1つのframeの一部のnative行（数行から100行超．1枚に複数本のこともあり，端が行の途中のこともある）が，50，100，150，200行先の行を循環的に持ちます（行 r に行 (r + 50k) mod 240 が入る）．次のframeでは直っています．無圧縮のQVGAの記録では，貼り付けられた行はその行のbyte単位の写しなので，同じframeの別の場所に同じ行が現れます．小さな帯は `find_seam` のしきい値に届かないことがあり，帯が複数あるとseamの行が分散します．

`find_band` は，各native行を50k行先の行と比べます（1列おき，3 channelの差の絶対値の平均）：

| 写しとみなす条件 | しきい値 |
| --- | --- |
| frame単独 | 差の平均が4階調以下 |
| 直前に受理したframeと比べる（readerが渡す） | 8以下で，直前のframeの同じ2行の差がそれより10以上大きい |

- 写しの行が2行以上続くと帯とします．大半が飽和した行（0–1 か 254–255）は根拠にせず，75 %を超える行が一致するずれ量（覆われたsensorのような一様な行）は無視します．
- 帯のframeはseamのframeと同じく破棄しますが，1枚で終わるので `recover_after` には数えません．接触で帯と誤って判定されても開き直しは起きません．開き直すと直前のframeは捨てます．
- 正常なQVGA 1枚あたり約0.2 ms，直前のframeと比べるときも0.5 ms以下です（開発用のdesktopのCPUで測定．`find_seam` は約1.2 ms）．numpyだけを使います．
- ずれ量は32,000 byte（YUYVのQVGA 50行）から計算します．VGAは25行刻みになりますが未検証です．刻みが違っても帯を見逃すだけです．
- 見つからないもの：1行ほどの帯と，写し元の行が別の帯で上書きされた帯（frameに写しが残らない）．

Rakuda2で確かめました（QVGA，DIGIT 2台，検査の前の生frameを保存，60 fps）．`sdk` の428秒の記録で，帯のあるframeが24枚ありました（うち22枚は幅6行以上）．すべて破棄され，11枚は `find_seam`，13枚は `find_band` だけが検出しました．この記録と `v4l2` の2回の記録（663秒）で，正常なframeの破棄は0枚，記録されたdatasetに残った帯も0枚でした．

記録で確かめたこと：

| データ | 結果 |
| --- | --- |
| 無圧縮のQVGAの記録（robopyのHDF5），103,744枚，接触が多い | 既知の帯のframe 2枚を検出（1枚は `find_seam` で），ほかのframeは検出なし |
| そのframeから各条件2,016枚に合成の帯（1–4本，byteの写し，端は行の途中）を入れたもの | 4–100行：frame単独で99.4–100 %，直前のframeありで99.8–100 %（`find_seam` は0–44 %）．2行：43–87 % / 62–97 % |
| roboloomのMP4の記録（非可逆）の既知の帯 12枚．σ 1.6 の雑音を足した場合も | 直前のframeありで12/12，frame単独で11/12 |
| 正常なMP4 frame 7,390枚（雑音あり・なし） | 検出なし |

### Image storage

画像sensorのnode YAML に `storage: video | image` を指定します（RealSense、DIGIT、Pika 手首cameraを含む V4L2）。既定は `video` で、従来の非可逆 MP4 です。`image` は可逆 PNG frameを Parquet に埋め込みます。DIGIT と背景の微小な画素差を使う場合に推奨します。同じdataset内で混在できます。不正な値は `validate` を含む設定読み込み時に拒否します。

PNG は一般に容量と PNG 圧縮・書き込み負荷が増えます。実際の容量と速度は画像内容と機器に依存します。非圧縮 RGB の参考値は 320×240×3、dataset fps 30 でsensorあたり 6.9 MB/s（640×480 は 27.6 MB/s）です。PNG の実測値ではありません。LeRobot の `image` の PNG 圧縮levelは 6 です。保存形式の変更は feature dtype の変更になるため、別のdataset `output` を指定してください。以前のschemaへの追記は拒否します。

live観測は引き続き HWC uint8 RGB です。LeRobot の読み出しは両形式とも既定で CHW float32、範囲 [0, 1] になり、checkpointの入力型は `VISUAL` のままです。保存形式は mock・合成frameのみで試験し、実機では未検証です。

`video` の MP4 の codec（既定 H.264，または AV1）は recorder の [`video_codec`](../reference/configuration/recorder.md#video-codec) で選びます．

[Configuration](../reference/configuration/sensors.md#image-storage)
