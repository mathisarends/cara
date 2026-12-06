"""Measure how strongly a wake word model reacts to your voice.

Records the microphone, or reads a recording saved earlier, runs the
openWakeWord model of one wake word over it and prints the peak score of every
utterance in it. Say the wake word several times with a pause of about two
seconds between attempts. A peak at or above ``wake_word.sensitivity`` in
cara.yml would have woken Cara.

    uv run python scripts/measure_wake_word.py hey_jarvis --seconds 60 --save takes.wav
    uv run python scripts/measure_wake_word.py alexa --replay takes.wav
"""

import argparse
import asyncio
import contextlib
import statistics
import warnings
import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from openwakeword.model import Model

from cara.extensions.local_audio import LocalMicrophone
from cara.extensions.wake_word import WakeWord

_SAMPLE_RATE = 16_000
_SAMPLE_WIDTH_BYTES = 2
# openWakeWord scores audio in 80 ms frames.
_FRAME_SAMPLES = 1_280
_FRAME_BYTES = _FRAME_SAMPLES * _SAMPLE_WIDTH_BYTES
_FRAME_SECONDS = _FRAME_SAMPLES / _SAMPLE_RATE
# Speech is louder than this many times the quietest fifth of the recording
# and reaches at least this share of its loudest moments. Both are relative,
# so a quiet microphone still has utterances.
_SPEECH_OVER_NOISE = 4.0
_SPEECH_SHARE_OF_LOUDEST = 0.2
# A healthy microphone peaks well above -20 dBFS when you speak to it.
_QUIET_PEAK_DBFS = -20.0
_FULL_SCALE = 32_768
_MAX_PAUSE_FRAMES = 5
_MIN_UTTERANCE_FRAMES = 3
# The model's score peaks shortly after the phrase ends.
_SCORE_LAG_FRAMES = 12
_THRESHOLDS = (0.5, 0.4, 0.3, 0.2, 0.1, 0.05)


@dataclass(frozen=True, slots=True)
class Utterance:
    start_frame: int
    end_frame: int
    peak_score: float

    @property
    def start_seconds(self) -> float:
        return self.start_frame * _FRAME_SECONDS

    @property
    def duration_seconds(self) -> float:
        return (self.end_frame - self.start_frame) * _FRAME_SECONDS


def main() -> None:
    arguments = _parse_arguments()
    wake_word = WakeWord(arguments.wake_word)
    if arguments.replay is not None:
        pcm = _read_wav(arguments.replay)
    else:
        pcm = _record_until_stopped(arguments.seconds, arguments.device, arguments.save)
    frames = _frames(pcm)
    _warn_if_quiet(frames)
    scores = _scores(frames, wake_word)
    speech_spans = _speech_spans(frames)
    utterances = _utterances(speech_spans, scores)
    _report(wake_word, utterances, scores)


def _parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Measure how strongly a wake word model reacts to your voice."
    )
    parser.add_argument("wake_word", choices=[word.value for word in WakeWord])
    parser.add_argument("--seconds", type=float, default=60.0)
    parser.add_argument(
        "--device",
        type=int,
        default=None,
        help="PortAudio input device index; the system default when left out",
    )
    parser.add_argument(
        "--save",
        type=Path,
        help="write the recording to a WAV file while it runs",
    )
    parser.add_argument(
        "--replay", type=Path, help="score a WAV file instead of recording"
    )
    return parser.parse_args()


def _record_until_stopped(
    seconds: float, device: int | None, save_path: Path | None
) -> bytes:
    """Record for ``seconds`` or until Ctrl+C, and return what was recorded.

    With ``save_path`` every chunk goes to the WAV file as it arrives, so the
    take survives even when the process is killed.
    """
    chunks: list[bytes] = []
    with contextlib.ExitStack() as stack:
        recording = None
        if save_path is not None:
            recording = stack.enter_context(wave.open(str(save_path), "wb"))
            recording.setnchannels(1)
            recording.setsampwidth(_SAMPLE_WIDTH_BYTES)
            recording.setframerate(_SAMPLE_RATE)
        try:
            asyncio.run(_record(seconds, device, chunks, recording))
        except KeyboardInterrupt:
            print("Stopped early, scoring what was recorded.", flush=True)
    if save_path is not None:
        print(f"Saved the recording to {save_path}")
    return b"".join(chunks)


async def _record(
    seconds: float,
    device: int | None,
    chunks: list[bytes],
    recording: wave.Wave_write | None,
) -> None:
    microphone = LocalMicrophone(device, frames_per_chunk=_FRAME_SAMPLES)
    needed_chunks = round(seconds / _FRAME_SECONDS)
    await microphone.start()
    print(
        f"Recording for {seconds:.0f} s, say the wake word now. Ctrl+C stops early.",
        flush=True,
    )
    try:
        async for chunk in microphone.stream_chunks():
            chunks.append(chunk)
            if recording is not None:
                # writeframes rewrites the header, so the file stays readable.
                recording.writeframes(chunk)
            if len(chunks) >= needed_chunks:
                break
    finally:
        await microphone.stop()
    print("Recording finished.", flush=True)


def _read_wav(path: Path) -> bytes:
    with wave.open(str(path), "rb") as recording:
        is_model_format = (
            recording.getframerate() == _SAMPLE_RATE
            and recording.getnchannels() == 1
            and recording.getsampwidth() == _SAMPLE_WIDTH_BYTES
        )
        if not is_model_format:
            raise SystemExit(f"{path} must be 16 kHz, mono, 16 bit")
        return recording.readframes(recording.getnframes())


def _frames(pcm: bytes) -> list[np.ndarray]:
    whole_frames = len(pcm) // _FRAME_BYTES
    samples = np.frombuffer(pcm[: whole_frames * _FRAME_BYTES], dtype="<i2")
    return list(samples.reshape(whole_frames, _FRAME_SAMPLES))


def _scores(frames: list[np.ndarray], wake_word: WakeWord) -> list[float]:
    model_path = wake_word.model.path
    # onnxruntime warns about missing GPU providers it falls back from.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        model = Model(wakeword_model_paths=[str(model_path)])
    scores: list[float] = []
    for frame in frames:
        # predict returns a (scores, timings) tuple only with timing=True.
        prediction = model.predict(frame)
        if not isinstance(prediction, dict):
            raise TypeError("openWakeWord returned timings instead of scores")
        scores.append(float(prediction[model_path.stem]))
    return scores


def _warn_if_quiet(frames: list[np.ndarray]) -> None:
    if not frames:
        return
    peak_sample = max(int(np.abs(frame.astype(np.int32)).max()) for frame in frames)
    peak_dbfs = 20 * np.log10(max(peak_sample, 1) / _FULL_SCALE)
    if peak_dbfs < _QUIET_PEAK_DBFS:
        print(
            f"Warning: the loudest sample is {peak_dbfs:.0f} dBFS. The microphone "
            "level is very low; raise it in the system sound settings."
        )


def _speech_spans(frames: list[np.ndarray]) -> list[tuple[int, int]]:
    loudness = [
        float(np.sqrt(np.mean(frame.astype(np.float64) ** 2))) for frame in frames
    ]
    if not loudness:
        return []
    noise = float(np.percentile(loudness, 20))
    loudest = float(np.percentile(loudness, 99))
    speech_level = max(noise * _SPEECH_OVER_NOISE, loudest * _SPEECH_SHARE_OF_LOUDEST)
    spans: list[tuple[int, int]] = []
    for index, level in enumerate(loudness):
        if level < speech_level:
            continue
        if spans and index - spans[-1][1] <= _MAX_PAUSE_FRAMES:
            spans[-1] = (spans[-1][0], index + 1)
        else:
            spans.append((index, index + 1))
    return [
        (start, end) for start, end in spans if end - start >= _MIN_UTTERANCE_FRAMES
    ]


def _utterances(
    speech_spans: list[tuple[int, int]], scores: list[float]
) -> list[Utterance]:
    utterances: list[Utterance] = []
    for position, (start, end) in enumerate(speech_spans):
        next_start = (
            speech_spans[position + 1][0]
            if position + 1 < len(speech_spans)
            else len(scores)
        )
        window_end = min(end + _SCORE_LAG_FRAMES, next_start)
        peak_score = max(scores[start:window_end])
        utterance = Utterance(start_frame=start, end_frame=end, peak_score=peak_score)
        utterances.append(utterance)
    return utterances


def _report(
    wake_word: WakeWord, utterances: list[Utterance], scores: list[float]
) -> None:
    print(f'\n"{wake_word.phrase}" ({wake_word.value})')
    if not utterances:
        print("No speech found in the recording.")
        return
    print("   time  length  peak score")
    for utterance in utterances:
        print(
            f"{utterance.start_seconds:6.1f}s  {utterance.duration_seconds:5.1f}s"
            f"  {utterance.peak_score:.3f}"
        )
    peaks = [utterance.peak_score for utterance in utterances]
    median_peak = statistics.median(peaks)
    print(f"\nMedian peak {median_peak:.3f} over {len(peaks)} utterances")
    for threshold in _THRESHOLDS:
        woken = sum(peak >= threshold for peak in peaks)
        print(f"  sensitivity {threshold:.2f}: {woken}/{len(peaks)} would wake Cara")
    highest_score = max(scores)
    print(f"Highest score anywhere in the recording: {highest_score:.3f}")


if __name__ == "__main__":
    main()
