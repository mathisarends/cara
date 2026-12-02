import argparse
import asyncio
import shutil
import sqlite3
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

from cara.extensions.local_audio.input import MicrophoneAudioInput
from cara.extensions.speakers.recognizer import (
    MODEL_FILENAME,
    LocalSpeakerRecognizer,
    verify_model,
)

_MODEL_URL = f"https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/{MODEL_FILENAME}"


def _install_model(directory: Path) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / MODEL_FILENAME
    if target.is_file():
        return
    with TemporaryDirectory(dir=directory) as staging:
        downloaded_model = Path(staging) / MODEL_FILENAME
        with (
            urlopen(_MODEL_URL, timeout=60) as response,
            downloaded_model.open("wb") as download,
        ):
            shutil.copyfileobj(response, download)
        verify_model(downloaded_model)
        downloaded_model.replace(target)


def _read_wave(path: Path) -> bytes:
    with wave.open(str(path), "rb") as source:
        if (source.getframerate(), source.getnchannels(), source.getsampwidth()) != (
            16_000,
            1,
            2,
        ):
            raise ValueError(f"{path} must contain 16 kHz mono PCM16")
        return source.readframes(source.getnframes())


async def _record() -> bytes:
    microphone = MicrophoneAudioInput()
    print("Speak for five seconds.", flush=True)
    await microphone.start()
    pcm = bytearray()
    try:
        async for chunk in microphone.stream_chunks():
            pcm.extend(chunk)
            if len(pcm) >= 5 * microphone.sample_rate * 2:
                break
    finally:
        await microphone.stop()
    return bytes(pcm)


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Enroll or identify a local Cara speaker."
    )
    parser.add_argument(
        "--directory", type=Path, default=Path.home() / ".cara" / "speakers"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    enroll = commands.add_parser(
        "enroll", help="Enroll a new name from WAVs or the microphone"
    )
    enroll.add_argument("name")
    enroll.add_argument("wav", type=Path, nargs="*")
    identify = commands.add_parser(
        "identify", help="Identify a WAV or a microphone sample"
    )
    identify.add_argument("wav", type=Path, nargs="?")
    args = parser.parse_args()
    try:
        if args.command == "enroll":
            _install_model(args.directory)
        recognizer = LocalSpeakerRecognizer(args.directory)
        if args.command == "enroll":
            if args.wav:
                recordings = (_read_wave(path) for path in args.wav)
            else:
                recordings = (asyncio.run(_record()) for _ in range(3))
            recognizer.enroll(args.name, recordings)
            print(f"Enrolled {args.name}")
        else:
            pcm = _read_wave(args.wav) if args.wav else asyncio.run(_record())
            match = recognizer.identify(pcm)
            print(match.name or "unknown")
    except sqlite3.IntegrityError:
        parser.exit(1, f"Speaker already enrolled: {args.name}\n")
    except (OSError, ValueError, wave.Error, sqlite3.Error) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
