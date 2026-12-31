# Voice ID

Use this opt-in mode to let Cara recognize one voice without giving anyone access to your private assistant. Every spoken request, including your own, runs in a fresh guest call. You can chat, ask for the time or weather, and ask whether Cara recognizes you. Private history, memory, files, shell, cameras, home controls and automations stay outside the guest agent, even after a passkey check.

## Enroll locally

Stop Cara. In a quiet room on the host, run

```sh
uv run --extra voice-id python -m cara.voice.identity enroll
uv run --extra voice-id python -m cara.voice.identity check
```

Enrollment downloads the [WeSpeaker ResNet34 model](https://github.com/k2-fsa/sherpa-onnx/releases/tag/speaker-recongition-models) and checks its SHA-256 digest. Speak five different sentences, varying your distance from the local microphone. Use `--device "Microphone name"` to select another input. Only enroll yourself. Tell people who use Cara about the voice comparison.

Run `check` with new sentences. It prints a similarity score, not a probability. Try different rooms and, with permission, another speaker. Choose a threshold that separates their scores from yours. Higher values reject more voices. If the scores overlap, expect mistakes.

Add this section to `~/.cara/cara.yml` and restart with the extra installed.

```yaml
voice_id:
  name: Alex
  threshold: 0.6
```

```sh
uv run --extra voice-id python -m cara
```

Try “Hey Cara, can you tell who is speaking right now?” Cara compares roughly 1.5 seconds of speech on the host as GPT-Live listens. Short requests can stay anonymous. A recording, an imitation or overlapping voices can produce a false match. A match provides a name hint only. Each follow-up or interruption opens a new call and loses the previous context.

## Verify the owner on Windows

Optionally run `uv run --extra voice-id python -m cara.voice.identity pair` on the Windows host. Register a passkey for `cara.localhost` in the Windows dialog. Set `passkey: true` under `voice_id` and restart.

Ask “Cara, please authenticate me with my passkey.” After a voice match Cara can request one Windows verification for the current turn. Approve only a request you just made. Enter any PIN in the Windows dialog. The passkey confirms the account for that request. It grants no ongoing access or tool permissions.

## Privacy and removal

Cara stores the voice vector and any paired public credential in `~/.cara/voice-id/`. Protect that folder. Enrollment audio stays in memory. Normal conversation audio still goes to GPT-Live and the models can receive the matched name. Guest exchanges stay out of Cara's conversation database. Existing recording and tracing settings still apply. Scheduled announcements and reminders can still play aloud.

Stop Cara and run `uv run --extra voice-id python -m cara.voice.identity forget` to remove both local references. Delete the passkey separately in your passkey manager. Remove `voice_id` and restart to restore the usual assistant with full voice access. A configured profile or pairing that is missing prevents startup.
