from pathlib import Path

from harnessed import Plugin, SkillSource

_SKILLS_DIRECTORY = Path(__file__).parent / "skills"


class SonosSkills(Plugin):
    """Teach Cara to control Sonos speakers through the sonos command-line program."""

    def skills(self) -> list[SkillSource]:
        return [_SKILLS_DIRECTORY]
