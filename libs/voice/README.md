# Cara Voice

Cara listens for a wake word locally. Once activated, it streams echo-filtered mono PCM to Deepgram Flux using Vocalbin. Each confirmed utterance becomes one text prompt in a Hermes ACP session. Cara groups the assistant's text deltas into short phrases and sends them to Deepgram Aura over a preconnected synthesis WebSocket. Audio goes straight to the selected output.

## Run

Configure Hermes Agent with its model provider and make the `hermes` executable available on PATH. Set `DEEPGRAM_API_KEY` in the environment or in a `.env` file in the directory you launch from. From the repository root run

```sh
hermes acp --check
uv run --project libs/voice --python 3.14 cara-voice
```

Say **Hey Mycroft**, then your request. Speak during an answer to interrupt it. Follow-ups share the ACP conversation until the listening window expires. Ctrl+C releases the microphone, playback device, speech streams and agent subprocess.

## Configuration

The defaults use the system microphone and speaker, multilingual Flux and the German Viktoria voice. To override them, place a `voice.yml` in the launch directory or pass `cara-voice --config path/to/voice.yml`. A minimal example follows.

```yaml
hermes:
  command: [hermes, acp]
deepgram:
  stt_model: flux-general-multi
  tts_model: aura-2-viktoria-de
session:
  speech_start_timeout: 8
activation:
  wake_word:
    word: hey_mycroft
barge_in:
  type: speech
```

The speech-start timeout is in seconds and stops counting once Flux detects speech. The next listening window opens after playback finishes. Earcons can be enabled through `integrations.sounds.enabled`. For a central Hermes installation, set `hermes.command` to a stdio launcher such as `[ssh, -T, my-hermes, /home/me/.local/bin/hermes, acp]` and `hermes.cwd` to an absolute workspace path on that host.

## Turn handling

- Wake word detection, echo cancellation, pre-roll and speech interruption run on the device. Microphone audio goes to Deepgram while Cara is listening for a turn.
- Only a final Flux transcript opens a prompt. ACP assistant text is spoken. Thought chunks and tool payloads stay out of synthesis. The voice client declines interactive tool approval requests.
- The first speakable phrase triggers an early TTS flush. Cara groups later text into longer phrases and flushes each on the same connection. Vocalbin enforces the provider's flush budget. INFO logs record elapsed time from the final transcript to the first phrase and first synthesized audio.
- Interrupting playback drops queued audio for that turn, closes its synthesis stream and cancels a pending ACP prompt. Subsequent prompts reuse the session after the cancellation is acknowledged.

Embedders can construct a session with `VoiceSessionFactory`. Its device and backend dependencies can be injected for testing. Run the package tests from the repository root with `uv run --project libs/voice --python 3.14 pytest libs/voice/tests`.

[Vocalbin Deepgram adapters](https://github.com/mathisarends/vocalbin#deepgram-speech-to-text) · [Hermes ACP host integration](https://hermes-agent.nousresearch.com/docs/user-guide/features/acp)
