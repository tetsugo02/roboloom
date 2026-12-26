# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.0](https://github.com/tetsugo02/roboloom/releases/tag/v0.3.0) - 2026-12-26

### Features

- **config, recording, runtime, ui**: give an experiment's episodes fields, and ask for others when saving ([`9ebcd00`](https://github.com/tetsugo02/roboloom/commit/9ebcd004908aa5a14974d36473fb11a17c86c60b))
- **cli, config, ui**: change one value of a node on the command line (`--set PATH=VALUE`) ([`b51b459`](https://github.com/tetsugo02/roboloom/commit/b51b45933290699afd44c8edfd239f0aada0892e))
- **config, policy, cli**: build an experiment file on another, and set its dataset rate and recorder ([`a6cdeac`](https://github.com/tetsugo02/roboloom/commit/a6cdeacfdb9b4d389fcdf1b831f753fc2334dea0))
- **hooks, runtime, ui**: let a hook tell the operator, hand over to the leader or end the episode ([`d4983c5`](https://github.com/tetsugo02/roboloom/commit/d4983c5afcf17e6f7963e622bbe02acd1752d152))
- **hooks, runtime, config**: tell hooks of every episode, in collection too ([`c7e6fbd`](https://github.com/tetsugo02/roboloom/commit/c7e6fbdb72e9019ff90d31a896c4fa0b828e6d4a))
- **hooks, recording, runtime**: keep what each hook did and noted ([`ff96785`](https://github.com/tetsugo02/roboloom/commit/ff96785cf9d5d072509325b4eda2153c1f64fa28))
- **ui, config**: ring the terminal's bell when an episode starts, ends or fails ([`1100be7`](https://github.com/tetsugo02/roboloom/commit/1100be7402e1f1010803d74c91fc280412a27fe9))
- **ui, config**: save with a verdict, stop and save, and choose the keys of the operator screen ([`e390df3`](https://github.com/tetsugo02/roboloom/commit/e390df3d819333a1914ed57717f4c38bb20528ee))
- **ui**: keep the quality warnings of the last saved episode in the banner ([`85c3e7a`](https://github.com/tetsugo02/roboloom/commit/85c3e7a05bbf95bd3bc1b88ba2eed9482b583580))
- **robots, inputs, drivers**: let Rakuda2 use only some of its 17 joints ([`316d364`](https://github.com/tetsugo02/roboloom/commit/316d364f737da90d130ff5f98052d814fd222374))
- **sensors**: add DerivedSensor, a sensor computed from other nodes ([`87af74d`](https://github.com/tetsugo02/roboloom/commit/87af74d165c2875f7a7e0343de65d0577c8c9008))
- **controllers**: pass observed samples to every controller and run input-less ones on a timer ([`aca1203`](https://github.com/tetsugo02/roboloom/commit/aca1203c687e3db1d48eb309c9a73f46a7c767a9))
- **session**: read the newest samples from Python and end an episode from on_tick ([`fc40a9b`](https://github.com/tetsugo02/roboloom/commit/fc40a9b65d3222b1e32c85d37e34b3f64cb1ea47))
- **cli, recording**: delete episodes and keep the others' verdicts and records (`roboloom delete-episodes`) ([`102909a`](https://github.com/tetsugo02/roboloom/commit/102909aa988b3a4ecd46f71ba3b61c5f2d5d67a2))
- **ui, cli, recording**: show an episode's index in the dataset, and label the last one ([`12d5616`](https://github.com/tetsugo02/roboloom/commit/12d5616cd0606820756625a06d3708d35ea37278))
- **cli, recording**: count an evaluation's results by task, policy and field (`roboloom results`) ([`360eef1`](https://github.com/tetsugo02/roboloom/commit/360eef184833960112d6bef292791ed3c22118ad))
- **recording, runtime, ui**: keep the outcome of runs that ended early (ESTOP, FAULT, failures) ([`a92b720`](https://github.com/tetsugo02/roboloom/commit/a92b720dd500372746bf65c04bb6a1c46e0502dd))
- **recording, runtime, cli**: keep named values (fields) with an episode ([`10ddc5d`](https://github.com/tetsugo02/roboloom/commit/10ddc5d36374d5a68ef3bd49f78ecdbd1624d7fb))
- **cli, ui**: say at the start and on the screen that infer without a task saves nothing ([`6d5408f`](https://github.com/tetsugo02/roboloom/commit/6d5408f3ad391b627d9333a6a7d9549f5fac1ff1))
- **inputs, mock**: let a mock Rakuda-mini leader move by itself ([`c0d85fe`](https://github.com/tetsugo02/roboloom/commit/c0d85fe687e692fc6b72b3a1ea910f1c7036a599))
- **policy, cli**: check a policy and its hooks on a recorded episode ([`fc05d2a`](https://github.com/tetsugo02/roboloom/commit/fc05d2a3bf3119aa06b060abf1c2fc978fadd0bc))
- **policy, runtime, ui, cli**: load another policy into the running dataflow ([`019e3bf`](https://github.com/tetsugo02/roboloom/commit/019e3bf2dae47b9c3c0ef3baf4446a94235d6f05))
- **policy, controllers**: give a policy the times of its observation when it asks ([`110e290`](https://github.com/tetsugo02/roboloom/commit/110e2909d8e5323e3e5a1589a16313c8b4061a55))
- **policy, hooks, runtime**: keep each node's output and tracebacks in &lt;node>.log ([`ccda4b3`](https://github.com/tetsugo02/roboloom/commit/ccda4b3a049e8c5c010fc583b4ab846549ee76e2))
- **Breaking:** **sensors**: read DIGIT through V4L2 by default on Linux, drop band frames, survive failed reads ([#106](https://github.com/tetsugo02/roboloom/pull/106)) ([`16b479e`](https://github.com/tetsugo02/roboloom/commit/16b479ed5c77843e6b0a3a1330ece674e304d82e))

### Bug Fixes

- **examples, docs**: restart the example filter after an input gap, and do not claim that the example arm holds ([`0f26ab3`](https://github.com/tetsugo02/roboloom/commit/0f26ab3b838426bfef497d0a592f535874dc912e))
- **config, cli**: say into whose dataset a derived experiment records, and let a dollar sign through ([`d604a0f`](https://github.com/tetsugo02/roboloom/commit/d604a0fb6e409a532e7580e72941ea6e329e58d6))
- **hooks, runtime**: bound the wait for hooks per event, and keep what they record ([`f65ba7d`](https://github.com/tetsugo02/roboloom/commit/f65ba7d4a1f889ca9c5c2e8111320d1134ddb366))
- **hooks, runtime**: wait for a hook's event as long as intended at a takeover ([`f739b23`](https://github.com/tetsugo02/roboloom/commit/f739b23792874e141100632ffe5b59fbb4340eb2))
- **runtime, ui**: wait for the followers' stop before home and teleop instead of assuming it ([`3492cf2`](https://github.com/tetsugo02/roboloom/commit/3492cf27bd5504a8a54cfeda9d16aa54f02a7f71))
- **ui**: ignore a status that arrives while the operator screen closes ([`0418a68`](https://github.com/tetsugo02/roboloom/commit/0418a68af807311233826919b92e8c9cff6652a0))
- **runtime**: take home and teleop sent right after a stop ([`1905407`](https://github.com/tetsugo02/roboloom/commit/19054079d4b174cd0bdffbff83d095f53a70dcdc))
- **cli, ui**: open the launcher for `launch` whatever options are given ([`e53863b`](https://github.com/tetsugo02/roboloom/commit/e53863b3665ceaf4c04e79d4e6d58bc9939afa79))
- **ui**: use the task typed after `start` in record and infer ([`f210e71`](https://github.com/tetsugo02/roboloom/commit/f210e71e45696ee36da04065be46c26438b64471))
- **robots**: check the goals of the used joints, too, before `unused: hold` gives torque ([`a95b911`](https://github.com/tetsugo02/roboloom/commit/a95b911b083fbff7c26f85ff7cb86f7c7f8837e3))
- **recording, ui**: treat a subclass of the policy controller like the built-in one ([`ac0b4bc`](https://github.com/tetsugo02/roboloom/commit/ac0b4bcd5d0c755a72d6e69456565720e616a274))
- **runtime, recording**: keep a running episode when a second start is refused, and correct the review findings ([`0e66632`](https://github.com/tetsugo02/roboloom/commit/0e66632b05573013539e8705aa25e8829ab6bd60))
- **cli, config, recording**: find a misspelled factory and a wrong sensor class before recording ([`c5135e5`](https://github.com/tetsugo02/roboloom/commit/c5135e529ed533b8c14135c556d063de9157a0cd))
- **config, session**: refuse a loaded configuration that was changed ([`875fbf3`](https://github.com/tetsugo02/roboloom/commit/875fbf325919f7406337937d207edf8fbe757132))
- **session**: refuse mock and options for a loaded configuration ([`eb602e3`](https://github.com/tetsugo02/roboloom/commit/eb602e38cae9c2a92f4858e7ab69f1ac62a67c74))
- **recording, docs**: correct the review findings on label last and delete-episodes ([`d71185b`](https://github.com/tetsugo02/roboloom/commit/d71185bad299455dda496cedfeca524e483edac5))
- **config, recording**: read dataset_fps as a whole number and explain a decimal fps in an existing dataset ([`4ccaea0`](https://github.com/tetsugo02/roboloom/commit/4ccaea04eb60ea6f4a8030b5a1fa5dd5202852ce))
- **policy, runtime**: refuse a load_policy that was lost, and free the policy it replaced ([`90cbf71`](https://github.com/tetsugo02/roboloom/commit/90cbf7189009f86069e549ff35c8a839bed82b2f))
- **policy, controllers, runtime, ui**: connect again to a restarted policy server ([`2adf9d0`](https://github.com/tetsugo02/roboloom/commit/2adf9d0b5fefde5a55325c481a5bf53043057578))
- **policy, core**: say where a module was looked for and which import failed ([`3324bed`](https://github.com/tetsugo02/roboloom/commit/3324bedfac61c8b92186d88d4ac6ded6d9f5be5f))
- **ui**: end Move home when the pose is reached instead of waiting for leader alignment ([#107](https://github.com/tetsugo02/roboloom/pull/107)) ([`81c17d2`](https://github.com/tetsugo02/roboloom/commit/81c17d2bde28f2c5d4d3f99b3a2a6422cba943b2))

### Documentation

- **hooks**: correct the check command and say which hook is for what ([`5668c43`](https://github.com/tetsugo02/roboloom/commit/5668c43987094b3062f446db333c6bda37177464))
- **contribution, examples, config**: say what a sensor, input or controller class needs, with two working examples ([`4607ee6`](https://github.com/tetsugo02/roboloom/commit/4607ee6ef7474228ecf21a44be40dc86ca20d27a))
- **skill, api**: correct what the Agent Skill says about templates, leaders and own types ([`116c122`](https://github.com/tetsugo02/roboloom/commit/116c122fde309813617608d7f1926a7bef06cb40))
- **policy, recording**: give a policy's paths as absolute paths and complete the statistics command ([`8a5ad6d`](https://github.com/tetsugo02/roboloom/commit/8a5ad6d00b11f25e7282546e3737a8f6b3939dd1))
- **robots, sensors**: match the templates, the extras and the safety traits ([`8aef7ca`](https://github.com/tetsugo02/roboloom/commit/8aef7cae3b0f76255436cbe6ff4b3636682db30c))
- **cli, ui**: remove a command that does not exist and correct the operator screen pages ([`10be5a7`](https://github.com/tetsugo02/roboloom/commit/10be5a74482f8929ca3f534de9860501f68ca1fd))
- **config, viewer**: correct the experiment example and the tables with shifted columns ([`d534921`](https://github.com/tetsugo02/roboloom/commit/d534921a07b7adf0a91d393191999a019eed34b7))

### Tests & Tuning

- let the new tests fail, not hang, when the code they test breaks ([`6a78bde`](https://github.com/tetsugo02/roboloom/commit/6a78bdec9ac237d387f4d243050b3bd38dcb6dcf))
- **viewer**: wait until the stopped server has closed its ports ([`c152909`](https://github.com/tetsugo02/roboloom/commit/c152909d28a37220dae15a7809831ab892ad74b1))

## [0.2.4](https://github.com/tetsugo02/roboloom/releases/tag/v0.2.4) - 2026-12-15

### Features

- **policy, controllers, inputs**: teleop_sync and pickup_blend_s for smooth policy takeovers ([#104](https://github.com/tetsugo02/roboloom/pull/104)) ([`43b7ebe`](https://github.com/tetsugo02/roboloom/commit/43b7ebeb5776445f7416ea86898a50fe30a55bab))
- **controllers**: keep selected follower joints in place during policy teleoperation ([#103](https://github.com/tetsugo02/roboloom/pull/103)) ([`95bf0d4`](https://github.com/tetsugo02/roboloom/commit/95bf0d46d4a8f9cf2987087b6b608243e7f9042e))
- **sensors**: continuously capture DIGIT and USB camera frames and publish the latest sample ([#102](https://github.com/tetsugo02/roboloom/pull/102)) ([`b1f56d4`](https://github.com/tetsugo02/roboloom/commit/b1f56d4a175c599531e103e0f79af74687be8db5))

### Bug Fixes

- **policy, runtime, ui**: Issue #72 inference evaluation (current-episode steps, fail on policy stop, policy provenance, sync inference vs max_age_ms) ([#101](https://github.com/tetsugo02/roboloom/pull/101)) ([`bafd818`](https://github.com/tetsugo02/roboloom/commit/bafd8183dfe109dea5b6fe6431d7742c534f2493))

### Documentation

- **agents**: write commit messages and pull requests in English ([`5e696c9`](https://github.com/tetsugo02/roboloom/commit/5e696c97e54bb64a447117d97cf9cdcfbc1a1fa8))

## [0.2.3](https://github.com/tetsugo02/roboloom/releases/tag/v0.2.3) - 2026-12-02

### Features

- **ui, home**: Issue #72 UI と操作（home pose 選択・状態帯・大型ボタン・teleop toggle・拒否理由・launcher 復帰） ([#97](https://github.com/tetsugo02/roboloom/pull/97)) ([`df987dd`](https://github.com/tetsugo02/roboloom/commit/df987ddcf4de21a50da01f8b58c348902217750a))
- **controllers, ui**: episode の外での teleop を controller の種類に依らずに使えるようにする ([#71](https://github.com/tetsugo02/roboloom/pull/71)) ([`aa89491`](https://github.com/tetsugo02/roboloom/commit/aa89491a4c7091c84f426fcbb32ed5e2a4456920))
- **record, infer**: episode の終わりに保存か破棄かを選べるようにする ([#70](https://github.com/tetsugo02/roboloom/pull/70)) ([`d51d064`](https://github.com/tetsugo02/roboloom/commit/d51d064e905f54f679340ad1af9f3d564b8a0cb0))
- **controllers**: joint controller の関節ごとに alignment_tolerance を書けるようにする ([#69](https://github.com/tetsugo02/roboloom/pull/69)) ([`29ebfe5`](https://github.com/tetsugo02/roboloom/commit/29ebfe53272d5f6826b6f6b00bfc09aed7dcbb05))
- dependency の version 条件を緩和し Python 3.12+ に対応する ([#65](https://github.com/tetsugo02/roboloom/pull/65)) ([`1194f81`](https://github.com/tetsugo02/roboloom/commit/1194f81344dae1a03a8c441c8f01269231a12487))

### Bug Fixes

- **controllers, safety, ui, cli**: Issue #72 安全と誤操作（入力が途切れたら姿勢合わせをやり直す・parts の姿勢合わせの確認・FAULT で今の位置を保持・Discard と最初の home の確認・latch の表示・Ctrl-C で ESTOP して hold で終える） ([#99](https://github.com/tetsugo02/roboloom/pull/99)) ([`d89bacc`](https://github.com/tetsugo02/roboloom/commit/d89bacc3fbf042fc3aa96dd568102df88b6380fa))
- **recording, runtime, ui, cli**: Issue #72 データを失う・失敗を見落とす（spool を残す・node が落ちても保存できる・品質の警告を stop で出す・plain の note と終了 code・quit の前に release） ([#98](https://github.com/tetsugo02/roboloom/pull/98)) ([`3717f55`](https://github.com/tetsugo02/roboloom/commit/3717f55aad83c14277ff680f801a7de6f49e5009))
- **tests**: Rerun がない環境で viewer のテストを失敗させず skip する ([#67](https://github.com/tetsugo02/roboloom/pull/67)) ([`4432eaa`](https://github.com/tetsugo02/roboloom/commit/4432eaaddba977491b668bcf86d24428f02253d9))
- **viewer, ui**: viewer の URL 表示を上部の帯から Selected node の詳細へ移す ([#64](https://github.com/tetsugo02/roboloom/pull/64)) ([`ea9bd29`](https://github.com/tetsugo02/roboloom/commit/ea9bd297e0bd4c1fae95ef26059e3f0cc7c23d7c))

## [0.2.2](https://github.com/tetsugo02/roboloom/releases/tag/v0.2.2) - 2026-11-25

### Bug Fixes

- **viewer, digit**: viewer を実機で使えるようにし，DIGIT の継ぎ目のある画像を捨てて開き直す ([#62](https://github.com/tetsugo02/roboloom/pull/62)) ([`95b7189`](https://github.com/tetsugo02/roboloom/commit/95b7189df1a770f7244edac21cdf405d1b56b2c2))

### Refactoring

- **tests**: 重複・冗長なテストの削除・統合と高速化 ([#61](https://github.com/tetsugo02/roboloom/pull/61)) ([`9b615ce`](https://github.com/tetsugo02/roboloom/commit/9b615ceb3c027a3c74614cdb9e95d40116869399))

## [0.2.1](https://github.com/tetsugo02/roboloom/releases/tag/v0.2.1) - 2026-11-24

### Features

- **viewer**: 観測を Rerun に表示する任意の viewer node を足す ([#59](https://github.com/tetsugo02/roboloom/pull/59)) ([`aca9f2b`](https://github.com/tetsugo02/roboloom/commit/aca9f2b628e87ff28959e8a37316d2f70a35dcce))
- episodeの保存をbackgroundで行い，保存を待たずに次のepisodeを始められるようにする ([#57](https://github.com/tetsugo02/roboloom/pull/57)) ([`d8c84d1`](https://github.com/tetsugo02/roboloom/commit/d8c84d13fad5e62f9855a5a2b12a98a3457140e9))

### Bug Fixes

- background保存の障害・timeout時の状態同期とspool掃除を直す ([#58](https://github.com/tetsugo02/roboloom/pull/58)) ([`0d8460f`](https://github.com/tetsugo02/roboloom/commit/0d8460f84a8a7a20ade815450bb9ec7ed20ecb85))

## [0.2.0](https://github.com/tetsugo02/roboloom/releases/tag/v0.2.0) - 2026-11-17

### Features

- **hooks**: 方策から独立したフックを足し，v0.2.0 を出す ([#56](https://github.com/tetsugo02/roboloom/pull/56)) ([`f7a029b`](https://github.com/tetsugo02/roboloom/commit/f7a029bfc319b2e961054d18fe29c1cbbcdc39ec))
- **hooks**: 方策から独立したフック（周期ごとの step と episode のイベント）を足す ([`bd8e433`](https://github.com/tetsugo02/roboloom/commit/bd8e433d745db97172de2c45cdce6d60db840952))
- PiPER＋Pikaの機器を特定する roboloom setup と，ロボット別のtutorial ([#54](https://github.com/tetsugo02/roboloom/pull/54)) ([`11114ad`](https://github.com/tetsugo02/roboloom/commit/11114ad7bfa4824cfdf836a8a70a3252d40be7c9))

### Documentation

- 日本語docsの英語由来の専門用語を英語表記に統一し，表記方針を記録する ([#55](https://github.com/tetsugo02/roboloom/pull/55)) ([`897cc8b`](https://github.com/tetsugo02/roboloom/commit/897cc8b785b2970e76d92dc46b5d10b93139bd81))

## [0.1.0](https://github.com/tetsugo02/roboloom/releases/tag/v0.1.0) - 2026-11-16

### Features

- 自作方策のための口（観測履歴・hold・別プロセス・記録の再生） ([#26](https://github.com/tetsugo02/roboloom/pull/26)) ([`156a850`](https://github.com/tetsugo02/roboloom/commit/156a85085c901c28bf71d778e0145a953282063d))
- 方策の行動を制御周期に補間する（interpolation_multiplier） ([#21](https://github.com/tetsugo02/roboloom/pull/21)) ([`6fff15e`](https://github.com/tetsugo02/roboloom/commit/6fff15ec01c97a2d9efc1e284efb2ad0e5d65bac))
- 記録する動画の codec を選べるようにし，既定を H.264 にする ([#20](https://github.com/tetsugo02/roboloom/pull/20)) ([`b0cd869`](https://github.com/tetsugo02/roboloom/commit/b0cd86976e53f6ec1485b2236a1242aabfeb7214))
- Web カメラを OpenCV で取得し、OpenCV を共通依存にする ([#17](https://github.com/tetsugo02/roboloom/pull/17)) ([`2100a3b`](https://github.com/tetsugo02/roboloom/commit/2100a3b344a5710391be03b30ff863541d212974))
- 両手の Pika Sense で libsurvive を1つのノードで共有し，トラッカーをシリアル番号で識別する ([#16](https://github.com/tetsugo02/roboloom/pull/16)) ([`f75b77f`](https://github.com/tetsugo02/roboloom/commit/f75b77f12dbed412e6475877ed8a0036fd818e4c))
- ロボットごとの extras に依存を分け，Pika Sense の pysurvive を libsurvive の fork の wheel から入れる ([#15](https://github.com/tetsugo02/roboloom/pull/15)) ([`c87beff`](https://github.com/tetsugo02/roboloom/commit/c87beff02effa7ae356e34235e18752d774287dd))
- allow per-sensor lossless image storage ([#14](https://github.com/tetsugo02/roboloom/pull/14)) ([`3e1c637`](https://github.com/tetsugo02/roboloom/commit/3e1c63707c2a5160e8cdaa5e745b5ccde5e440ad))
- 依存先のプロジェクトのコーディングエージェント向けに Agent Skill を同梱し，docs とコードの食い違いを直す ([#13](https://github.com/tetsugo02/roboloom/pull/13)) ([`64574fc`](https://github.com/tetsugo02/roboloom/commit/64574fc13cc0f2014b31b4fd802cb9f056ffc732))
- Pika Sense を手に持って集め，相対の姿勢の行動に変換する（段階4 a,b，模擬あり，実機未検証） ([#12](https://github.com/tetsugo02/roboloom/pull/12)) ([`5781271`](https://github.com/tetsugo02/roboloom/commit/578127192996715da80902e9916e9a09fd8e9c25))
- 模擬で記録したデータを lerobot-train で学習し，推論までを通す（train の extra，試験，docs） ([#11](https://github.com/tetsugo02/roboloom/pull/11)) ([`abd8a23`](https://github.com/tetsugo02/roboloom/commit/abd8a23e7259a51036ff46a79e27768fd1aa8eee))
- 方策の推論で自作の方策と LeRobot の方策を扱う（模擬あり，実機未検証） ([#10](https://github.com/tetsugo02/roboloom/pull/10)) ([`20010c0`](https://github.com/tetsugo02/roboloom/commit/20010c0de598a47c29693d6c17089b01823ebd00))
- V4L2 の魚眼カメラ（v4l2_rgb）と Pika の手首カメラ（模擬あり，実機未検証） ([#9](https://github.com/tetsugo02/roboloom/pull/9)) ([`67c56f6`](https://github.com/tetsugo02/roboloom/commit/67c56f68d2554645ae64e2cec0faa66af4b0ecb7))
- Pika Sense の入力と IK コントローラで PiPER＋Pika Gripper を遠隔操作する（模擬あり，実機未検証） ([#8](https://github.com/tetsugo02/roboloom/pull/8)) ([`df5fb39`](https://github.com/tetsugo02/roboloom/commit/df5fb39ec8710d53e3094550a659adb6d2cdaa71))
- Pika Gripper のフォロワと，模擬の PiPER＋Pika 構成（実機未検証） ([#7](https://github.com/tetsugo02/roboloom/pull/7)) ([`74ca33b`](https://github.com/tetsugo02/roboloom/commit/74ca33bcb570084133eceb6a6933639457e53070))
- 複数フォロワ，安全に関わる性質の宣言，PiPER の CAN ドライバ（実機未検証） ([#5](https://github.com/tetsugo02/roboloom/pull/5)) ([`2046eed`](https://github.com/tetsugo02/roboloom/commit/2046eedc58c0417c237cabeafd60ea6f03584d76))
- ロボットごとの config.yaml と起動オプション，ランチャー，短いコマンド ([#4](https://github.com/tetsugo02/roboloom/pull/4)) ([`244ed1c`](https://github.com/tetsugo02/roboloom/commit/244ed1c1ab8d41e036ce6b273b120f2bb5564562))
- Rakuda2 バイラテラル制御（力の逆送）段階1〜5（実機未検証） ([#3](https://github.com/tetsugo02/roboloom/pull/3)) ([`292af43`](https://github.com/tetsugo02/roboloom/commit/292af43f5e0e44f968eb6aa4e366396ba4d3954f))
- Textual operator screens for run, record, infer and tune-gravity ([#2](https://github.com/tetsugo02/roboloom/pull/2)) ([`86c9c3c`](https://github.com/tetsugo02/roboloom/commit/86c9c3c3b46d6898e6b8c8a0fd9a9b8f625bf991))
- move leader and follower to a saved home pose; head lead; colored status ([`189a900`](https://github.com/tetsugo02/roboloom/commit/189a900082c39408524f2b635512cd2a40e2ebc2))
- run the Rakuda2 leader and follower at 120 Hz ([`29f64be`](https://github.com/tetsugo02/roboloom/commit/29f64be7de0aa1ef1bfda72379fa1a9bc044aacd))
- check alignment before every start; rename the leader device to rakuda_mini ([`e2f1262`](https://github.com/tetsugo02/roboloom/commit/e2f1262333bafd16c08bede9478b5f03fedac9d9))
- quit can turn the follower torque off ([`ba57898`](https://github.com/tetsugo02/roboloom/commit/ba57898d0eed9e80812944b4c42f6e01c76d47fc))
- lock selected leader joints and compensate head yaw for torso rotation ([`47cfc5c`](https://github.com/tetsugo02/roboloom/commit/47cfc5c3e7d4b15b0a6aa1d1b017e1e98713af9a))
- policy controller node and roboloom infer ([`2ec47a6`](https://github.com/tetsugo02/roboloom/commit/2ec47a6d8b1d4ce009c78db1ab5a2fa8109eb74c))
- Session directs the dora dataflow from Python; roboloom record ([`595564f`](https://github.com/tetsugo02/roboloom/commit/595564fdb55ed091816f5d9ae35ef47bd47464a1))
- Rakuda-2 hardware collection, control laws and operator screen ([`06c12bf`](https://github.com/tetsugo02/roboloom/commit/06c12bf66e45747fc6f5f300e80c332c239a50a7))
- Introduce new robot and sensor modules ([`b62b5ff`](https://github.com/tetsugo02/roboloom/commit/b62b5ff2abe5c1089112bb35e1fbf302100ddc1e))

### Bug Fixes

- 保存したエピソードを，プロセスが落ちても失わない ([#32](https://github.com/tetsugo02/roboloom/pull/32)) ([`2f2c691`](https://github.com/tetsugo02/roboloom/commit/2f2c691e8eb7f4421654aacdbdfd5562db46a99f))
- DIGIT を digit extra に分け，opencv-python-headless に依存する digit-interface の fork を使う ([#18](https://github.com/tetsugo02/roboloom/pull/18)) ([`ba75ca7`](https://github.com/tetsugo02/roboloom/commit/ba75ca78dff6a69cec1b2c804aaaa36aa3634a36))
- YAML が mode: mock のとき，ランチャーの要約に HARDWARE と出さない ([#6](https://github.com/tetsugo02/roboloom/pull/6)) ([`f3fa49b`](https://github.com/tetsugo02/roboloom/commit/f3fa49b86e92d41188f7fe21dcba7743df67144e))
- a leader released by estop or release keeps running instead of crashing ([`00e8db7`](https://github.com/tetsugo02/roboloom/commit/00e8db76f0c451529422cf0b2d19950a150337df))
- pin setup-uv to a published action tag ([`d1529d4`](https://github.com/tetsugo02/roboloom/commit/d1529d4a47cf2e191bb2d8215fb20b8975dda763))
- dataflow nodes use roboloom's own interpreter and dora ([`7b1f1f0`](https://github.com/tetsugo02/roboloom/commit/7b1f1f0e8b14eb61ddaf0b8b6bf39a49f67b8172))
- recorder status crashed on numpy counts; leader watchdog 500 ms ([`3ff6f09`](https://github.com/tetsugo02/roboloom/commit/3ff6f09d5b2f11ed29e3343bb5e5b654b0398061))
- resolve Pyright type errors in runtime and tests ([`dddeb1b`](https://github.com/tetsugo02/roboloom/commit/dddeb1ba47d53b99d9a1f7c74376a056f4e46772))
- warn before starting an unaligned controller ([`0e25870`](https://github.com/tetsugo02/roboloom/commit/0e2587098c206c3e516bd5d464fa273b82ea4094))

### Performance

- cut Dynamixel bus time per control tick ([`dcae63e`](https://github.com/tetsugo02/roboloom/commit/dcae63e626bd00599fd95a8d8c8d692c2764a0aa))

### Refactoring

- setup steps return data and take an Operator; CLI is a thin layer ([`d0af877`](https://github.com/tetsugo02/roboloom/commit/d0af87786f82bfd32c0eea61f5d55314393bf089))

### Documentation

- READMEをOSS標準構成に整理し，Pythonバージョン別CIバッジを追加する ([#50](https://github.com/tetsugo02/roboloom/pull/50)) ([`3ed2097`](https://github.com/tetsugo02/roboloom/commit/3ed20978be25b9a442e994c665ab1116e1fc821c))
- AGENTS.md に他のロボットへの影響とサブエージェントの規則を加える ([`1dfb4f9`](https://github.com/tetsugo02/roboloom/commit/1dfb4f9a74aca234a888d403cb19b723323a2658))
- bilateral control design based on FACTR 2 (not implemented) ([`719da16`](https://github.com/tetsugo02/roboloom/commit/719da1600db87a6e1de130e14349c3c7c741c3f0))
- use uv Git dependencies for user installation ([`1588966`](https://github.com/tetsugo02/roboloom/commit/15889667e349ecae5ae3445974373356e3f1f734))
- Add Roboloom theme styles and language switcher functionality ([`99f93fb`](https://github.com/tetsugo02/roboloom/commit/99f93fb09c950bfaa3b818615e45b49a1e06f36c))
- Python API guide; public names; Session reports failed nodes ([`b6fa80d`](https://github.com/tetsugo02/roboloom/commit/b6fa80d188e74df072f78b70d62145ebc8e629cd))
- update formatting instructions in AGENTS.md and improve code readability in README.md ([`254d898`](https://github.com/tetsugo02/roboloom/commit/254d898d6ba6a32e0f812620ca3a045bfb53d69a))
- gravity tuning guide; README for roboloom init projects; logs next to the experiment ([`fdcccaf`](https://github.com/tetsugo02/roboloom/commit/fdcccaf4948b5b55f4edd4960c3b985cd04661f9))
- right gripper tracking gap was the grasp, confirmed from recorded current ([`5db6c99`](https://github.com/tetsugo02/roboloom/commit/5db6c990349c4a809a894b229a78439167a1b543))

### Tests & Tuning

- 補間の指令周期を，保存のあとではなく記録中に確かめる ([#24](https://github.com/tetsugo02/roboloom/pull/24)) ([`e21c922`](https://github.com/tetsugo02/roboloom/commit/e21c92270e011ceca7f2db1d91584c53d26d222c))
- right leader arm gravity gains and holds ([`78d8f04`](https://github.com/tetsugo02/roboloom/commit/78d8f049a0404464f0d0dfb201f8d723f5904d8a))
- live, joint-by-joint gravity compensation tuning with a guide ([`49b38ac`](https://github.com/tetsugo02/roboloom/commit/49b38ac74215dc20271c58fe4e8033be45592c43))

### CI & Maintenance

- リリースCI/CD・CHANGELOG自動生成・CLI --version・タグ指定インストール手順を追加する ([#53](https://github.com/tetsugo02/roboloom/pull/53)) ([`1e0f1fa`](https://github.com/tetsugo02/roboloom/commit/1e0f1fab54b89e7b22a3fc4713a5952341bd29c6))
- MITライセンスとパッケージメタデータを追加する ([#51](https://github.com/tetsugo02/roboloom/pull/51)) ([`e283c93`](https://github.com/tetsugo02/roboloom/commit/e283c93a0d62eae73782aea507cfad8263619228))
- ソースコード以外の変更でテスト・docs CIを起動しないようトリガーを絞る ([#52](https://github.com/tetsugo02/roboloom/pull/52)) ([`6b7b63d`](https://github.com/tetsugo02/roboloom/commit/6b7b63d51e783388040d875e107f67e0de3c6198))
- E2E テストを手動ワークフロー（e2e.yml）へ分離する ([#46](https://github.com/tetsugo02/roboloom/pull/46)) ([`8fab1e3`](https://github.com/tetsugo02/roboloom/commit/8fab1e35562edced379a26e357b1d43b191b4c63))
- 軽量テストと E2E の分離・並列化，トリガーと AGENTS.md の更新 ([#45](https://github.com/tetsugo02/roboloom/pull/45)) ([`69a203d`](https://github.com/tetsugo02/roboloom/commit/69a203d1c4d2b2abf4e4c9d11804d8e89f2fe3d1))
- deploy bilingual documentation to GitHub Pages ([`415d791`](https://github.com/tetsugo02/roboloom/commit/415d791c12bc1e98f9cc24cb17b3bca7320f70f6))

### Other Changes

- #47・#48 を main に入れる（Python 3.12〜3.14，LeRobot 0.7.0，NumPy の override） ([#49](https://github.com/tetsugo02/roboloom/pull/49)) ([`7cca22e`](https://github.com/tetsugo02/roboloom/commit/7cca22e427eee8ed522aabda7375544bb604452d))
- #33〜#43 を main に入れる（実験ファイル，extends，推論の続行，docs の作り直しなど） ([#44](https://github.com/tetsugo02/roboloom/pull/44)) ([`f24dafd`](https://github.com/tetsugo02/roboloom/commit/f24dafd45ac955a7f629a9c6c6a59baaff561d72))
- #27〜#30 を main に入れる（非同期推論・関節の対応の省略・pchip・Rakuda2 の parts と Pika） ([#31](https://github.com/tetsugo02/roboloom/pull/31)) ([`beabebf`](https://github.com/tetsugo02/roboloom/commit/beabebfd21545ea4d8573537a0fb4f1dabd47087))
- 方策の home と介入（#22・#23）を main に入れる ([#25](https://github.com/tetsugo02/roboloom/pull/25)) ([`839f0a8`](https://github.com/tetsugo02/roboloom/commit/839f0a826f23650368bcf9bd5bd2f7ad229e3bee))
- Support independent sensor selection and PCM/mel audio across robots ([#19](https://github.com/tetsugo02/roboloom/pull/19)) ([`d4959c7`](https://github.com/tetsugo02/roboloom/commit/d4959c73fbc66bfeca27764b220909e9cb1150f4))
- "Claude PR Assistant workflow" ([`56d98cb`](https://github.com/tetsugo02/roboloom/commit/56d98cba19bf3b43efb8fd4047e6580467f15910))
- Enhance live session management and user prompts ([`6a88548`](https://github.com/tetsugo02/roboloom/commit/6a8854857500d1f9406d053a0bb3c8df21f6561a))
- rakuda2 lab unit: gravity tuning from tune-gravity (both arms) ([`ea3390a`](https://github.com/tetsugo02/roboloom/commit/ea3390a47d2eb9f6a79c4e02a9698f4b7dc0ba43))
- roboloom init: per-robot templates in .roboloom/&lt;robot>/, the lab Rakuda-2 moved there ([`87683f3`](https://github.com/tetsugo02/roboloom/commit/87683f309b911183e5a71f07d6e68f0371292288))
- breakaway hold; leader example gains from gravity-check ([`bc31a25`](https://github.com/tetsugo02/roboloom/commit/bc31a25aa4693065ff128808de4d4150c8c0a53d))
- try several multiples of the configured gains per pose ([`e017279`](https://github.com/tetsugo02/roboloom/commit/e017279a778918197cdde18dd7939825aab27aa0))
- show pose, g(q) and sent current at the release; save a trace ([`99be4db`](https://github.com/tetsugo02/roboloom/commit/99be4dbb04f58b1c007031802451689e6e057344))
- release the arm with and without compensation at the same pose and compare drift ([`7502d04`](https://github.com/tetsugo02/roboloom/commit/7502d047a6e87097091d0438d1103ff36011abf6))
- mirror-consistent arm directions, RMS limit on the joints the model explains, elbow on ([`4c58eb1`](https://github.com/tetsugo02/roboloom/commit/4c58eb1e0b1c227ac8026ad731da1d263f25db71))
- leader gravity example: full gain on the shoulders (0.5 sent only ~20-30 mA, too little to feel) ([`2bfd9e8`](https://github.com/tetsugo02/roboloom/commit/2bfd9e87c70154ca2a59ca0115dab2bae7149eda))
- restore .codegraph/ and ignore logs/ on separate lines ([`ae4f15b`](https://github.com/tetsugo02/roboloom/commit/ae4f15b5e8e307fc5d10909e52f08785c9d3049e))
- leader trace: record every control tick and show sent/measured current ([`dca5eae`](https://github.com/tetsugo02/roboloom/commit/dca5eaed8d24f36fce511bd3870786c00e18183f))
- report explained current per joint; compensate only the shoulders for now ([`230fff4`](https://github.com/tetsugo02/roboloom/commit/230fff499a9982ea1c5b9e5b7c07385768b41989))
- one number or one per joint ([`7958ff5`](https://github.com/tetsugo02/roboloom/commit/7958ff599c3ac81978e4988b1e1fec7558ddfd0a))
- leader gravity: a fired bus watchdog freezes goal current, so detect it and keep Current Limit low ([`0e2abee`](https://github.com/tetsugo02/roboloom/commit/0e2abeeac0588bb3c2dc20fb968832eb03df72a2))
- bench test that the Bus Watchdog stops a current-mode motor ([`5601f5e`](https://github.com/tetsugo02/roboloom/commit/5601f5ed7be8e0091b1434ba208584a8ca533dd2))
- record joint travel for current-mode runaway checks ([`5a563f2`](https://github.com/tetsugo02/roboloom/commit/5a563f2384bd10882713caabde51df8bc895951f))
- gravity identification: drop failed measurements robustly and report them ([`d417a29`](https://github.com/tetsugo02/roboloom/commit/d417a29caeb2f6fdcd62858a14832c2708b76d59))
- gravity identification: shared link moments, pose-averaged approaches, stricter acceptance ([`43bcd33`](https://github.com/tetsugo02/roboloom/commit/43bcd33a1413f1a706bc908bd4a7e5268d297725))
- align gravity leader and calibration templates with the probed hardware ([`7da74e2`](https://github.com/tetsugo02/roboloom/commit/7da74e2d3669233585e70090108ffbff2b303f57))
- update .gitignore to include .codegraph and remove extraPaths from VSCode settings ([`67e486f`](https://github.com/tetsugo02/roboloom/commit/67e486fd9e197ae91c8a048b9f4c421d7f8f932e))
- init commit ([`ed428e4`](https://github.com/tetsugo02/roboloom/commit/ed428e4175f17082e541f847a7c0bf8174af2bbc))


