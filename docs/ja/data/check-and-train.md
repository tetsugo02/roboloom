# 検査と学習

記録したdatasetを学習の前に検査し，使わないepisodeを除いて，LeRobotで学習する手順です．

## datasetを検査する { #check-dataset }

`roboloom check-dataset [robot]` は，datasetを読むだけで検査します（[CLI](../reference/cli.md#check-dataset)）．robotの名前（`--with`・`--without` で記録したときのoption）か，datasetのdirectoryを指定します．

```bash
uv run roboloom check-dataset --with policy
```

| 出力 | 中身 |
| --- | --- |
| 要約 | episode数，行数，fps，robot，記録したroboloomの版，fileの数．episodeごとの記録があれば成否の数（`labels: 7 success, 3 failure, ...`） |
| `problems` | 壊れているところ：読めないfile，`info.json` とepisodeのmetadataの数の食い違い，episode番号の飛び，動画の欠落と動画と行数の不一致，書きかけのepisode |
| `notes` | 学習の前に知っておくべきこと：`*.valid` の列ごとの，0の行の割合．`action` がすべて0の行の割合（指令のない行を保持した目標で埋める前に記録したもの） |
| `episode spool:`（`notes` 内） | [spool](recording.md#background-saving) に残った保存待ちと未確定のepisode数 <span class="status status--mock">模擬のみ</span> |
| `episodes failed to save and are kept in roboloom_spool`（`notes` 内） | 保存失敗が記録されたepisodeの数と直近のerror．同じdatasetを記録用に開き直すと再試行する．1件を破棄するには記録sessionを終了し，該当する `roboloom_spool/<seq>` directoryを削除する <span class="status status--mock">模擬のみ</span> |

- `problems` があると，終了code 1で終わります．
- datasetへの書き込みが中断された場合，`--recover` は途中の書き込みを戻してから検査します．同じdatasetを記録用に開き直すと，途中の書き込みを戻し，残ったspoolのepisodeも処理します（[保存したepisodeの扱い](recording.md#saved-episodes)）．
- <span class="status status--mock">模擬のみ</span> uploadや学習の前に記録sessionを終了し，`problems: none` と出ても `episode spool:` の通知を確認します．spoolにepisodeが残っていたら，同じdatasetを記録用に開き直し，処理を終えてから再検査します．
- `valid` の意味は [有効flag](format.md#valid)，0の行の値は [欠損の扱い](format.md#missing-data) にあります．

## 悪いepisodeを除く { #excluding-episodes }

episodeごとの指標（[episodeごとの記録](recording.md#episode-records)）から，学習に使うepisodeを選べます．

```python
from roboloom.recording import episodes

records = episodes.read(".roboloom/rakuda2/datasets/rakuda2")
keep = [
    index
    for index, record in sorted(records.items())
    if record.get("metrics", {}).get("action_valid_rate", 0) >= 0.9
]
print(keep)
```

選んだ番号を `lerobot-train` の `--dataset.episodes` に渡すと，そのepisodeだけで学習します．

```bash
uv run lerobot-train \
  --dataset.repo_id=local/rakuda2 \
  --dataset.root=.roboloom/rakuda2/datasets/rakuda2 \
  --dataset.episodes='[0, 1, 3, 4]' \
  --policy.type=act --policy.device=cuda --policy.push_to_hub=false \
  --trackio.enable=false \
  --output_dir=outputs/train/act_rakuda2
```

- `--dataset.episodes` は行を選ぶだけです．正規化の統計は，dataset全体の `meta/stats.json` のまま使います．除いたepisodeに外れた値がある場合は，除いたdatasetを作ります（[episodeを消す](#delete-episodes)）．
- dataset全体の統計を計算し直すときは，LeRobotの `lerobot-edit-dataset` を使います．`record` か `train` のextraで入ります．模擬のdatasetとLeRobot 0.7.0で確かめています． <span class="status status--mock">模擬のみ</span>

    ```bash
    uv run lerobot-edit-dataset --repo_id local/rakuda2 \
      --root .roboloom/rakuda2/datasets/rakuda2 \
      --new_repo_id local/rakuda2-stats \
      --new_root .roboloom/rakuda2/datasets/rakuda2-stats \
      --operation.type recompute_stats
    ```

    - `--repo_id` は，`--root` を書いても必須です．
    - 結果は `--new_root` に，元のdatasetの写しとして書きます．`--new_root` を省くと，projectではなく `~/.cache/huggingface/lerobot/` の下に書きます．
    - `--new_root` のdirectoryがすでにあると，それを `<name>_old` に移し，前の `<name>_old` は消します．
    - 画像の統計は計算し直さず，元のまま写します．LeRobot 0.7.0では `--operation.skip_image_video false` を付けても同じです．
- `lerobot-train` の `--dataset.*` には，`action.valid` などで行を選ぶ設定はありません．行を選ぶときは，`LeRobotDataset(...).hf_dataset` を読んで自分で除いてください（[欠損の扱い](format.md#missing-data)）．

## episodeを消す { #delete-episodes }

<span class="status status--mock">模擬のみ</span> `roboloom delete-episodes` は，指定したepisodeを除いた新しいdatasetを作ります（[CLI](../reference/cli.md#delete-episodes)）．元のdatasetは変えません．

```bash
uv run roboloom delete-episodes rakuda2 2 5 --output .roboloom/rakuda2/datasets/rakuda2-clean --reason "dropped the cup"
```

1. 記録を終了します．記録中か保存待ちのepisodeがある間は，commandが拒否します．`background_save: false` のときに分かるのは，保存中のepisodeだけです．
2. commandを実行します．新しいdatasetを `check-dataset` と同じように検査し，元の番号と新しい番号を表示します（`renumbered: 0..1 -> 0..1, 3..4 -> 2..3, 6 -> 4`）．
3. 新しいdatasetに続けて記録するときは，元のdirectoryの名前を付けます．使う `mv` はcommandが表示します．元のdirectoryは，新しいdatasetを確かめるまで残しておきます．

| 対象 | 新しいdataset |
| --- | --- |
| 行，動画，統計 | 残したepisodeのもの．番号は0から振り直す．統計は残したepisodeだけのもの |
| 成否，メモ，`fields`，指標，方策の記録 | episodeの新しい番号で残る（[episodeごとの記録](recording.md#episode-records)） |
| 途中で終わった回 | すべて残る．どのepisodeにも属さないため（[途中で終わった回](recording.md#aborted-runs)） |
| `meta/roboloom.json` | 起動ごとの `first_episode` を新しい番号に直し，残したepisodeのない起動は除く．`edited` に，日付，消したepisode（元の番号），理由，元のdirectoryの名前が残る（[datasetのmetadata](recording.md#metadata)） |
| 自分で作ったfile | 写さず，変えもしない．番号でepisodeを指すhookのlogや表は，元の番号のまま |

LeRobotの `lerobot-edit-dataset --operation.type delete_episodes` は，roboloomのfileを写しません．成否，メモ，方策の記録は失われます．

## LeRobotで学習する { #training }

roboloomが記録したdataset（LeRobotDataset v3.0）は，そのまま `lerobot-train` で学習できます．必要なextra，command，学習したcheckpointの使い方は [LeRobotで学習する](../policy/lerobot.md#training) にあります．

- `--dataset.repo_id` は構成の `repo_id`，`--dataset.root` はrobotのdirectoryから見た `output` です．
- `lerobot-train` は `*.valid` の列を見ません．`action.valid` が0の行の `action` には，followerが保持している目標が入ります．
- GPUで学習する前に，`labstatus` でGPUの空きを確かめてください．
- 自作のmodelを学習する例は [記録から自分のmodelまで](../policy/custom.md#from-recording-to-model) にあります．
