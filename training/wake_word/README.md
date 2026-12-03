# Wake-word training

Trains a custom [openWakeWord](https://github.com/dscripka/openWakeWord) model,
such as "Hey Cara", that Cara's `wake_word` extension loads through
`wakewordkit.CustomWakeWord`. Everything runs on the CPU; no GPU is needed.

This is a standalone project with its own environment (Python 3.12, Piper TTS,
PyTorch). It does not touch Cara's dependencies.

## How it works

openWakeWord turns audio into 96-dimensional speech embeddings every 80 ms with
a frozen, pretrained frontend. A wake-word model is only a small classifier
that looks at the last 16 embeddings (about 2 s of audio) and outputs a score.
Training it therefore needs labelled 2 s windows, not hours of GPU time:

1. **download**: Piper voices (about 1,350 German, Dutch and English
   speakers), 270 room impulse responses, 11 h of validation embeddings and
   the first 1M windows (about 3 GB) of openWakeWord's precomputed ACAV100M
   negative features. The 17 GB file is fetched with a byte-range request, so
   only the prefix is downloaded.
2. **synthesize**: Piper speaks the wake word, near misses ("Hey Clara",
   "Hey Carla", "Karaoke", ...) and everyday sentences with random speakers
   and speaking rates. Text in `[[ ]]` is raw IPA, so English voices say the
   German "Kara" instead of "Care-a".
3. **features**: each clip is placed in a 2 s window and augmented with
   reverb, background noise, babble, EQ, speed and gain, then embedded.
4. **train**: a 3-layer MLP learns from balanced batches of positives,
   near misses, speech, noise and ACAV windows. Negatives weigh more as
   training goes on. Every 1,000 steps it measures recall and false
   activations per hour on the 11 h validation stream, keeps the best
   checkpoint within the false-activation budget and exports ONNX.

Your own recordings are optional but improve the model the most: they are
the only data with your voice, microphone and room.

## Usage

Run all commands from this folder.

```sh
uv run wake-word-training download
uv run wake-word-training synthesize
uv run wake-word-training features
uv run wake-word-training train        # -> runs/hey_cara/hey_cara.onnx + report.json
uv run wake-word-training phrases      # fire rate per wake-word / near-miss phrase
uv run wake-word-training listen       # live microphone test
```

Every step skips work that already exists. To regenerate a step, delete its
output in `data/` (for example `data/features/hey_cara/`).

### Adding your own voice

```sh
uv run wake-word-training devices                  # pick the microphone index
uv run wake-word-training record positive --takes 60 --device 1
uv run wake-word-training record negative --minutes 5 --device 1
uv run wake-word-training record background --minutes 10 --device 1
```

- **positive**: say the wake word once per prompt. The prompt suggests
  variations (quiet, loud, far away, fast, ...). Every third take is held out
  for testing.
- **negative**: talk normally for a few minutes without the wake word:
  read aloud, use names such as Clara, Carla or Kara (without "hey").
- **background**: the room as it usually sounds (TV, music, kitchen). It is
  mixed into training windows as noise.

Then delete `data/features/hey_cara/` and run `features` and `train` again.
`score` shows how a model rates individual files:

```sh
uv run wake-word-training score data/recordings/hey_cara/positive
```

## Reading the report

`runs/<name>/report.json` lists every evaluation. The important numbers:

- `synthetic_recall` / `recorded_recall`: share of held-out wake-word windows
  above 0.5. Recorded recall is the one that matters.
- `false_positives_per_hour`: activations on 11 h of mixed audio (speech,
  music, noise). Below 0.5 is usable; below 0.2 is good.
- `adversarial_false_accept_rate`: share of near-miss windows ("Hey Clara")
  that fire.

`phrases` speaks every phrase of the recipe a few times with clean voices and
streams it through the model like a microphone. It shows which near misses
still fire, which is usually the most useful hint for the next iteration
(more takes of that phrase, or a new near miss in the recipe).

## Lessons from the first model

- The Piper MLS voices (`de_DE-mls`, `nl_NL-mls`) babble for 2-5 s on short
  phrases. As wake-word or near-miss speakers they poisoned a third of the
  data, so the recipe limits them to sentences and synthesis regenerates
  wake-word clips longer than `max_positive_seconds`. Each clip has a
  `.json` manifest with voice, speaker and text for this kind of debugging.
- Near misses must also be placed where the wake word sits in the window
  (at its end); otherwise the model never learns to tell them apart there.
- Negatives need a strong loss weight and hard-negative mining, or the model
  fires on random audio many times per hour.

## Shipping a model to Cara

Copy `runs/hey_cara/hey_cara.onnx` to
`cara/extensions/wake_word/resources/hey_cara.onnx`. Cara uses it through
`HEY_CARA` in `cara/extensions/wake_word/models.py`. Tune `sensitivity` in
`WakeWordSettings` if it fires too rarely or too often.

## Layout

```
hey_cara.yaml                 recipe: phrases, voices, counts, training settings
src/wake_word_training/
  download.py                 voices, impulse responses, negative features
  synthesize.py               Piper TTS clips
  augment.py                  2 s windows with reverb, noise, EQ, gain
  features.py                 embeddings per feature set
  train.py                    classifier, evaluation, ONNX export
  record.py                   own recordings
  listen.py                   live and file-based testing
data/                         generated, git-ignored
runs/                         trained models and reports, git-ignored
```

A new wake word only needs a copy of `hey_cara.yaml` with other phrases and a
different `name`, then `--recipe <file>` on every command.
