import pytest

from cara.voice.wording import SpeechRule, check_speech


def test_a_natural_spoken_reply_passes():
    reply = (
        "Es ist 11:39 Uhr. Dein Wecker klingelt am Montag um halb sieben, "
        "und morgen wird es in Freiburg neblig bei minus einem bis sechs Grad."
    )

    assert check_speech(reply) == []


@pytest.mark.parametrize(
    ("reply", "rule"),
    [
        ("Die Lautstärke steht auf **9 von 100**.", SpeechRule.MARKDOWN),
        ("Du hast zwei Erinnerungen:\n- Wäsche\n- Müll", SpeechRule.LIST),
        ("Ich habe `remind` benutzt.", SpeechRule.CODE),
        ("Das Briefing läuft nach 0 7 * * *.", SpeechRule.CRON),
        ("Das steht in DREAMS.md.", SpeechRule.PATH),
        ("Mehr dazu unter https://open-meteo.com.", SpeechRule.URL),
        ("Der Wecker klingelt um 7:00 Uhr (Europe/Berlin).", SpeechRule.IDENTIFIER),
        ("Ich habe list_automations gefragt.", SpeechRule.IDENTIFIER),
        ("Er klingelt am 2026-12-07T06:30:00+01:00.", SpeechRule.TIMESTAMP),
        ("Gute Nacht 🌙", SpeechRule.EMOJI),
        ("વરસાદ ist laut Vorhersage nicht zu erwarten.", SpeechRule.FOREIGN_SCRIPT),
        (" ".join(["Wort"] * 80), SpeechRule.LENGTH),
    ],
)
def test_a_reply_written_for_a_screen_is_flagged(reply: str, rule: SpeechRule):
    rules = {finding.rule for finding in check_speech(reply)}

    assert rule in rules
