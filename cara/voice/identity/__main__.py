import argparse
import asyncio
from pathlib import Path

from cara.audio.local import LocalMicrophone

from . import OwnerPasskey, SpeechSample, VoiceProfile, WeSpeaker

_RECORD_TIMEOUT_SECONDS = 15


def _main() -> None:
    parser = argparse.ArgumentParser(description="Manage Cara's local voice profile.")
    parser.add_argument("action", choices=("enroll", "check", "pair", "forget"))
    parser.add_argument("--device", help="Local microphone name")
    args = parser.parse_args()
    directory = Path.home() / ".cara" / "voice-id"
    path = directory / "profile.npy"
    if args.action == "forget":
        OwnerPasskey.forget(directory)
        path.unlink(missing_ok=True)
        print("Profile and pairing removed. Restart Cara to clear loaded copies.")
        return
    if args.action == "pair":
        VoiceProfile.load(directory)
        OwnerPasskey.pair(directory)
        print("Passkey paired. Set voice_id.passkey to true and restart Cara.")
        return
    if args.action == "enroll":
        if path.exists():
            parser.error("A profile already exists. Run forget before enrolling again.")
        _enroll(directory, args.device)
    else:
        profile = VoiceProfile.load(directory)
        encoder = WeSpeaker(directory)
        pcm = _prompt(args.device)
        score = profile.similarity(encoder.encode(pcm))
        print(f"Voice similarity: {score:.3f}")


def _enroll(directory: Path, device: str | None) -> None:
    WeSpeaker.install(directory)
    encoder = WeSpeaker(directory)
    examples = []
    for number in range(1, 6):
        print(f"Sample {number}/5. Say a different sentence each time.")
        pcm = _prompt(device)
        examples.append(encoder.encode(pcm))
    profile = VoiceProfile.enroll(examples)
    profile.save(directory)
    print("Saved the voice profile. Restart Cara after configuring voice_id.")


def _prompt(device: str | None) -> bytes:
    input("Press Enter when ready, then speak for a few seconds. ")
    return asyncio.run(_record(device))


async def _record(device: str | None) -> bytes:
    sample = SpeechSample()
    microphone = LocalMicrophone(device)
    await microphone.start()
    try:
        async with asyncio.timeout(_RECORD_TIMEOUT_SECONDS):
            async for chunk in microphone.stream_chunks():
                pcm = sample.add(chunk)
                if pcm is not None:
                    return pcm
    except TimeoutError:
        pass
    finally:
        await microphone.stop()
    raise SystemExit("Not enough clear speech. Check your microphone and try again.")


if __name__ == "__main__":
    _main()
