# Recording

The part of `roboloom.recording` that reads and checks a recorded dataset. The columns are listed in [Dataset features](../dataset-features.md) and the procedure is in [Checking the data and training](../../data/check-and-train.md). This page holds the descriptions generated from the docstrings.

## Checking a dataset { #check-dataset }

::: roboloom.recording.check.check_dataset
    options:
      heading_level: 3

::: roboloom.recording.check.DatasetReport
    options:
      heading_level: 3

## Deleting episodes { #delete-episodes }

::: roboloom.recording.edit
    options:
      heading_level: 3
      members:
        - delete_episodes
        - renumber
        - describe_renumbering

## Episode records { #episodes }

::: roboloom.recording.episodes
    options:
      heading_level: 3
      members:
        - read
        - lines
        - label
        - summary
        - total
        - last
        - saved
        - read_aborted
        - aborted
        - check_label
        - check_fields
        - field_text

## Counting an evaluation's results { #results }

::: roboloom.recording.results
    options:
      heading_level: 3
      members:
        - table
        - tally
        - write_csv
        - describe
        - Tally

## Features { #features }

::: roboloom.recording.features
    options:
      heading_level: 3
