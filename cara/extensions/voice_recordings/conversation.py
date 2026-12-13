import io
import wave
from uuid import UUID

import numpy as np

from cara.voice import VoiceRecording


class ConversationMix:
    """Joins the turns of each conversation into one recording to listen through.

    Both sides of every turn play one after another in the order they started,
    with a short pause between them, at one shared sample rate.
    """

    def __init__(self) -> None:
        self._recordings: dict[UUID, list[VoiceRecording]] = {}

    def add(self, recording: VoiceRecording) -> bytes:
        """Add the recording; return its whole conversation so far as WAV."""
        conversation_id = recording.conversation.id
        recordings = self._recordings.pop(conversation_id, [])
        recordings.append(recording)
        # Reinserting keeps the most recently active conversation last.
        self._recordings[conversation_id] = recordings
        while len(self._recordings) > _MAX_OPEN_CONVERSATIONS:
            oldest = next(iter(self._recordings))
            del self._recordings[oldest]
        return _joined_wav(recordings)


_PAUSE_SECONDS = 0.4
# Conversations whose audio is still kept for the next upload.
_MAX_OPEN_CONVERSATIONS = 4


def _joined_wav(recordings: list[VoiceRecording]) -> bytes:
    ordered = sorted(recordings, key=lambda recording: recording.started_at)
    # The assistant's synthesized speech usually has the higher rate; the
    # user's side is upsampled to it so neither loses quality.
    sample_rate = max(recording.audio_format.sample_rate for recording in ordered)
    pause = np.zeros(round(_PAUSE_SECONDS * sample_rate), dtype=np.int16)
    parts: list[np.ndarray] = []
    for recording in ordered:
        samples = _mono_samples(recording, sample_rate)
        parts.extend((samples, pause))
    joined = np.concatenate(parts)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(joined.tobytes())
    return buffer.getvalue()


def _mono_samples(recording: VoiceRecording, sample_rate: int) -> np.ndarray:
    """The recording as 16-bit mono samples at the given rate."""
    audio_format = recording.audio_format
    if audio_format.sample_width != 2:
        raise ValueError(
            f"Cannot join {audio_format.sample_width * 8}-bit audio into a conversation"
        )
    samples = np.frombuffer(recording.pcm, dtype=np.int16).astype(np.float32)
    if audio_format.channels > 1:
        frames = len(samples) // audio_format.channels
        interleaved = samples[: frames * audio_format.channels]
        samples = interleaved.reshape(frames, audio_format.channels).mean(axis=1)
    if audio_format.sample_rate != sample_rate and len(samples) > 0:
        duration_seconds = len(samples) / audio_format.sample_rate
        target_length = round(duration_seconds * sample_rate)
        source_times = np.arange(len(samples)) / audio_format.sample_rate
        target_times = np.arange(target_length) / sample_rate
        samples = np.interp(target_times, source_times, samples)
    return np.clip(np.round(samples), -32768, 32767).astype(np.int16)
