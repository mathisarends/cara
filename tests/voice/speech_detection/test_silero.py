from cara.voice.speech_detection import SileroVoiceActivityDetector


def test_bundled_model_reads_16_khz_windows_and_hears_no_speech_in_silence() -> None:
    detector = SileroVoiceActivityDetector()
    silence = bytes(detector.window_samples * 2)

    assert detector.sample_rate == 16_000
    assert detector.window_samples == 512
    assert detector.speech_probability(silence) < 0.1
    detector.reset()
    assert detector.speech_probability(silence) < 0.1
