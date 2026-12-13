import re
from dataclasses import dataclass
from enum import StrEnum


class SpeechRule(StrEnum):
    """Something in a reply that sounds wrong when a voice reads it out."""

    MARKDOWN = "markdown"
    LIST = "list"
    CODE = "code"
    CRON = "cron"
    PATH = "path"
    URL = "url"
    IDENTIFIER = "identifier"
    TIMESTAMP = "timestamp"
    EMOJI = "emoji"
    # Letters of another script, such as a stray word a model slipped in.
    SCRIPT = "script"
    LENGTH = "length"


@dataclass(frozen=True, slots=True)
class SpeechFinding:
    rule: SpeechRule
    excerpt: str


def check_speech(text: str) -> list[SpeechFinding]:
    """Find what a listener would stumble over if ``text`` were spoken.

    Cara's replies go to speech synthesis as they are, so markup, lists, cron
    expressions, file paths, IDs and machine timestamps are read out literally.
    Each finding names one rule and the text that broke it, once per excerpt.
    """
    findings: list[SpeechFinding] = []
    seen: set[tuple[SpeechRule, str]] = set()
    for rule, pattern in _PATTERNS:
        for match in pattern.finditer(text):
            excerpt = match.group(0).strip()
            if (rule, excerpt) in seen:
                continue
            seen.add((rule, excerpt))
            finding = SpeechFinding(rule, excerpt)
            findings.append(finding)
    words = len(text.split())
    if words > _MAX_SPOKEN_WORDS:
        seconds = round(words / _WORDS_PER_SECOND)
        length = SpeechFinding(SpeechRule.LENGTH, f"{words} words, about {seconds} s")
        findings.append(length)
    return findings


# Beyond about half a minute of speech a listener loses the thread.
_MAX_SPOKEN_WORDS = 70
_WORDS_PER_SECOND = 2.5

_PATTERNS: tuple[tuple[SpeechRule, re.Pattern[str]], ...] = (
    (
        SpeechRule.MARKDOWN,
        re.compile(
            r"\*\*[^*\n]+\*\*"
            r"|__[^_\n]+__"
            r"|(?<![\w*])\*[^*\s][^*\n]*?\*(?![\w*])"
            r"|^#{1,6}\s.*$"
            r"|\[[^\]\n]+\]\([^)\s]+\)"
            r"|^\s*\|.*\|\s*$",
            re.MULTILINE,
        ),
    ),
    (SpeechRule.LIST, re.compile(r"^\s*(?:[-*•]|\d{1,2}[.)])\s+\S.*$", re.MULTILINE)),
    (SpeechRule.CODE, re.compile(r"`[^`\n]+`|```|[{}]")),
    (
        SpeechRule.CRON,
        # Five schedule fields with at least one wildcard or step, or the word itself.
        re.compile(
            r"(?<![\w*/])(?=[\d*/,\- ]*[*/])(?:[\d*/,-]+ ){4}[\d*/,-]+(?![\w*/])"
            r"|\bcron\w*",
            re.IGNORECASE,
        ),
    ),
    (
        SpeechRule.PATH,
        re.compile(
            r"~[/\\][^\s,;]*"
            r"|\b[A-Za-z]:\\[^\s,;]*"
            r"|(?<![\w.])/(?:[\w.-]+/)+[\w.-]*"
            r"|\b[\w-]+\.(?:md|ya?ml|json|jsonl|sqlite3?|py|txt|toml|log|wav|sh)\b"
        ),
    ),
    (SpeechRule.URL, re.compile(r"\bhttps?://\S+|\bwww\.\S+")),
    (
        SpeechRule.IDENTIFIER,
        re.compile(
            # UUIDs, long hex IDs, IP addresses, IANA time zones, snake_case
            # tool or field names and the tags the runtime wraps messages in.
            r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b"
            r"|\b(?=[0-9a-f]*\d)(?=[0-9a-f]*[a-f])[0-9a-f]{12,}\b"
            r"|\b\d{1,3}(?:\.\d{1,3}){3}\b"
            r"|\b(?:Africa|America|Asia|Atlantic|Australia|Europe|Indian|Pacific)"
            r"/[A-Za-z_]+\b"
            r"|\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b"
            r"|</?[a-z_]+(?:\s[^<>]*)?>"
        ),
    ),
    (
        SpeechRule.TIMESTAMP,
        re.compile(
            r"\b\d{4}-\d{2}-\d{2}(?:[T ]\d{2}:\d{2}(?::\d{2})?(?:\.\d+)?)?"
            r"(?:Z|[+-]\d{2}:?\d{2})?"
            r"|\bUTC[+-]\d{1,2}(?::\d{2})?"
        ),
    ),
    (SpeechRule.EMOJI, re.compile("[\U0001f300-\U0001faff☀-➿⭐]")),
    (
        SpeechRule.SCRIPT,
        # A letter outside the Latin script, with the marks and letters after it.
        re.compile(
            r"[^\W\d_\x00-ɏḀ-ỿ]"  # noqa: RUF001 -- bounds of Unicode blocks
            r"[^\s\x00-˿Ḁ-ỿ -⁯]*"  # noqa: RUF001 -- bounds of Unicode blocks
        ),
    ),
)
