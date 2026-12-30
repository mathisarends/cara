import asyncio

import numpy as np
import pytest
from doubles import settle

from cara.voice.wake_word.nearest import NearestMicrophone
from cara.voice.wake_word.prominence import prominence_db

_CHUNK_SAMPLES = 1_280


def _microphones(
    *, confirmation_seconds: float = 0.05, **prominences: float
) -> NearestMicrophone:
    measured = {name: (lambda db=db: db) for name, db in prominences.items()}
    return NearestMicrophone(measured, confirmation_seconds=confirmation_seconds)


async def test_the_nearer_microphone_answers_even_when_it_hears_the_word_later():
    microphones = _microphones(confirmation_seconds=5, corner=12.0, desk=25.0)

    async with asyncio.timeout(5):
        corner = asyncio.create_task(microphones.is_nearest("corner"))
        await settle()

        assert await microphones.is_nearest("desk")
        assert not await corner


async def test_a_farther_microphone_stays_silent_after_the_nearer_one():
    microphones = _microphones(corner=12.0, desk=25.0)

    assert await microphones.is_nearest("desk")
    assert not await microphones.is_nearest("corner")


async def test_a_louder_microphone_that_missed_the_word_does_not_block_the_answer():
    microphones = _microphones(corner=12.0, television=30.0)

    assert await microphones.is_nearest("corner")


async def test_equally_loud_microphones_give_one_answer():
    microphones = _microphones(corner=20.0, desk=20.0)

    answers = await asyncio.gather(
        microphones.is_nearest("desk"), microphones.is_nearest("corner")
    )

    assert sorted(answers) == [False, True]


def _utterance(*, speech_dbfs: float, noise_dbfs: float) -> list[bytes]:
    levels = [noise_dbfs] * 15 + [speech_dbfs] * 10
    signal = np.sin(np.arange(_CHUNK_SAMPLES) * 0.3) * np.sqrt(2) * 32_768
    return [
        np.rint(signal * 10 ** (level / 20)).astype("<i2").tobytes() for level in levels
    ]


def test_prominence_ignores_how_far_a_microphone_is_turned_up():
    quiet = _utterance(speech_dbfs=-35, noise_dbfs=-55)
    turned_up = _utterance(speech_dbfs=-25, noise_dbfs=-45)

    assert prominence_db(quiet) == pytest.approx(prominence_db(turned_up), abs=0.5)


def test_a_microphone_that_mutes_its_noise_gains_no_unlimited_advantage():
    near = _utterance(speech_dbfs=-20, noise_dbfs=-58)
    gated = _utterance(speech_dbfs=-35, noise_dbfs=-120)

    assert prominence_db(near) > prominence_db(gated)


def test_silence_has_no_prominence():
    assert prominence_db([bytes(2 * _CHUNK_SAMPLES)] * 25) == 0.0
    assert prominence_db([]) == 0.0
