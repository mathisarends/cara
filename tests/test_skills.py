import asyncio
import json

from harnessed import Agent
from harnessed.models import ToolMessage, ToolStatus, UserMessage
from harnessed.plugins import Filesystem, LocalWorkspace, Skills
from harnessed.testing import ScriptedModel, call, reply

from cara.extensions.skills import SkillFiles, WorkspaceSkills

_MUSIC = "---\nname: music\ndescription: Play music.\n---\nFind a speaker.\n"
_RADIO = "---\nname: radio\ndescription: Play radio.\n---\nTune in.\n"
_TIMER = "---\nname: timer\ndescription: Set timers.\n---\nAsk for the length.\n"


def test_skill_changes_are_checked_versioned_and_never_bypassed(tmp_path):
    skills = tmp_path / "skills"
    (skills / "music").mkdir(parents=True)
    (skills / "music" / "SKILL.md").write_text(_MUSIC, encoding="utf-8")
    bundle_skills = tmp_path / "bundle"
    (bundle_skills / "radio").mkdir(parents=True)
    (bundle_skills / "radio" / "SKILL.md").write_text(_RADIO, encoding="utf-8")
    versions = tmp_path / "versions"
    model = ScriptedModel(
        [
            call("skill_manage", action="create", name="radio", content=_RADIO),
            call(
                "skill_manage",
                action="create",
                name="timer",
                content=_TIMER.replace("name: timer", "name: other"),
            ),
            call("skill_manage", action="create", name="timer", content=_TIMER),
            call("skills_list"),
            call("write_file", path="skills/music/SKILL.md", text=_RADIO),
            call(
                "skill_manage",
                action="patch",
                name="music",
                old_string="Find a speaker.",
                new_string="Use the requested room.",
            ),
            call("skill_manage", action="edit", name="radio", content=_RADIO),
            call("skill_manage", action="delete", name="timer"),
            reply("Done."),
        ]
    )
    plugins = [
        LocalWorkspace(root=tmp_path),
        Filesystem(),
        WorkspaceSkills(SkillFiles(skills, versions), tmp_path),
        Skills(bundle_skills),
    ]
    agent = Agent(model=model, plugins=plugins)

    async def scenario():
        async with agent.session() as session:
            await session.run("Tidy up the skills.")

    asyncio.run(scenario())

    results = [m for m in model.requests[-1].messages if isinstance(m, ToolMessage)]
    errors = [result.is_error for result in results]
    assert errors == [True, True, False, False, True, False, True, False]
    assert "bundle skill" in results[0].text
    assert "Skill name must match" in results[1].text
    listed = {item["name"]: item for item in json.loads(results[3].text)}
    assert listed["timer"]["loadable"] is False
    assert listed["radio"]["source"] == "bundle"
    assert results[4].status == ToolStatus.DENIED
    assert "read-only" in results[6].text
    music = (skills / "music" / "SKILL.md").read_text(encoding="utf-8")
    assert "Use the requested room." in music
    (kept_music,) = (versions / "music").glob("*.md")
    assert kept_music.read_text(encoding="utf-8") == _MUSIC
    assert not (skills / "timer").exists()
    (kept_timer,) = (versions / "timer").glob("*.md")
    assert kept_timer.read_text(encoding="utf-8") == _TIMER


def test_edited_skill_context_stays_before_the_conversation(tmp_path):
    skills = tmp_path / "skills"
    (skills / "music").mkdir(parents=True)
    (skills / "music" / "SKILL.md").write_text(_MUSIC, encoding="utf-8")
    updated = _MUSIC.replace("Play music.", "Play music by room.").replace(
        "Find a speaker.", "Use the requested room."
    )
    model = ScriptedModel(
        [
            call("load_skill", name="music"),
            call("skill_manage", action="edit", name="music", content=updated),
            reply("Läuft."),
            reply("Gern."),
        ]
    )
    plugins = [
        LocalWorkspace(root=tmp_path),
        WorkspaceSkills(SkillFiles(skills, tmp_path / "versions"), tmp_path),
    ]
    agent = Agent(model=model, plugins=plugins)

    async def scenario():
        async with agent.session() as session:
            await session.run("Spiel Musik.")
            await session.run("Danke.")

    asyncio.run(scenario())

    after_edit, follow_up = model.requests[-2:]
    assert isinstance(after_edit.messages[-1], ToolMessage)
    descriptions, loaded, opening, thanks = [
        message for message in follow_up.messages if isinstance(message, UserMessage)
    ]
    assert (
        descriptions.text == "Updated skill descriptions:\nmusic: Play music by room."
    )
    assert loaded.id == "skill:music"
    assert "Use the requested room." in loaded.text
    assert opening.text == "Spiel Musik."
    assert follow_up.messages[-1] == thanks
    assert thanks.text == "Danke."
