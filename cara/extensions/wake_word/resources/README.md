# Community wake word models

These openWakeWord models come from the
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
