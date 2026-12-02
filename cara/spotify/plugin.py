from pathlib import Path

from harnessed import Plugin, SkillSource

_SKILLS_DIRECTORY = Path(__file__).parent / "skills"


class SpotifySkills(Plugin):
    """Teach Cara to search and play Spotify through the spogo command-line program."""

    def skills(self) -> list[SkillSource]:
        return [_SKILLS_DIRECTORY]
