# Wake word models

## Hey Cara

`hey_cara.onnx` is Cara's own model, with the German pronunciation "Kara". The
trainer in [wakewordkit](https://github.com/mathisarends/wakewordkit/blob/main/docs/TRAINING.md)
builds it from
[hey_cara.yaml](https://github.com/mathisarends/wakewordkit/blob/main/examples/training/hey_cara.yaml),
so far with synthetic voices only.

| `sensitivity` | Synthetic "Hey Cara" clips detected | False activations in 5.6 min of real German speech |
| ------------- | ----------------------------------- | -------------------------------------------------- |
| 0.5           | 94 %                                | about 2                                            |
| 0.7           | 89 %                                | about 1                                            |
| 0.8           | 86 %                                | about 0.1                                          |

`hey_jarvis` did not activate once on the same speech. Set
`wake_word.sensitivity` to about 0.8 for `hey_cara`. Training it again with
recordings of the people who use it should improve both numbers.

## Community models

The other openWakeWord models come from the
[home-assistant-wakewords-collection](https://github.com/fwartner/home-assistant-wakewords-collection),
which the community trained and published under the MIT license. Cara renamed
each file to the wake word name it uses in `cara.yml`.

| Wake word     | Phrase          | Source file                       |
| ------------- | --------------- | --------------------------------- |
| `ok_jarvis`   | okay jarvis     | `en/ok_jarvis/ok_jarvis.onnx`     |
| `hey_friday`  | hey friday      | `en/hey_friday/hey_Friday!.onnx`  |
| `alfred`      | alfred          | `en/alfred/alfred.onnx`           |
| `mr_anderson` | mister anderson | `en/mr_anderson/Mr._Anderson.onnx` |

The collection publishes no accuracy figures for these four. Raise or lower
`wake_word.sensitivity` in `cara.yml` if one wakes Cara too often or too rarely.
