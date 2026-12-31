from collections.abc import Iterator
from dataclasses import dataclass
from itertools import groupby
from pathlib import Path
from tempfile import NamedTemporaryFile

import av

from cara.audio import AudioFormat

_SAMPLE_RATE = 24_000
_BIT_RATE = 96_000


@dataclass(frozen=True, slots=True)
class AudioBlock:
    start: float
    format: AudioFormat
    pcm: bytes


def write_mp3(path: Path, blocks: Iterator[AudioBlock]) -> bool:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete_on_close=False) as temporary:
        with av.open(temporary, "w", format="mp3") as output:
            stream = output.add_stream(
                "libmp3lame", rate=_SAMPLE_RATE, layout="mono", bit_rate=_BIT_RATE
            )
            position = 0
            for frame in _frames(blocks):
                frame.pts = position
                output.mux(stream.encode(frame))
                position += frame.samples
            if not position:
                return False
            output.mux(stream.encode())
        temporary.close()
        encoded = Path(temporary.name)
        encoded.replace(path)
    return True


def _frames(blocks: Iterator[AudioBlock]) -> Iterator[av.AudioFrame]:
    end = None
    for audio_format, group in groupby(blocks, key=lambda block: block.format):
        converter = av.AudioResampler(format="s16", layout="mono", rate=_SAMPLE_RATE)
        rate = audio_format.sample_rate
        width = audio_format.channels * audio_format.sample_width
        layout = "mono" if audio_format.channels == 1 else "stereo"
        for block in group:
            if end is None:
                end = block.start
            gap = round((block.start - end) * rate)
            while gap > 0:
                count = min(gap, rate)
                silence = av.AudioFrame(format="s16", layout=layout, samples=count)
                silence.sample_rate = rate
                silence.planes[0].update(bytes(count * width))
                yield from converter.resample(silence)
                gap -= count
            samples = len(block.pcm) // width
            frame = av.AudioFrame(format="s16", layout=layout, samples=samples)
            frame.sample_rate = rate
            frame.planes[0].update(block.pcm)
            yield from converter.resample(frame)
            end = max(end, block.start) + samples / rate
        yield from converter.resample(None)
