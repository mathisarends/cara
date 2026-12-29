import json

from harnessed import Agent
from harnessed.models import SystemMessage, ToolMessage, ToolStatus
from harnessed.plugins import FileTools, LocalWorkspace, Skills
from harnessed.testing import ScriptedModel, call, reply

from cara.workspace.skills import SkillFiles, WorkspaceSkills

_MUSIC = "---\nname: music\ndescription: Play music.\n---\nFind a speaker.\n"
_RADIO = "---\nname: radio\ndescription: Play radio.\n---\nTune in.\n"
_TIMER = "---\nname: timer\ndescription: Set timers.\n---\nAsk for the length.\n"


async def test_overlapping_edits_leave_notes_and_versioned_skills_unchanged(tmp_path):
    skills = tmp_path / "skills"
    skill = skills / "music" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    versions = tmp_path / "versions"
    note = tmp_path / "notes.md"
    original = (_MUSIC + "\n\nCheck the volume.\n").encode()
    note.write_bytes(original)
    skill.write_bytes(original.replace(b"\n", b"\r\n"))
    model = ScriptedModel(
        [
            call("edit", path=note.name, old="\n\n", new="\n"),
            call(
                "skill_manage",
                action="patch",
                name="music",
                old_string="\n\n",
                new_string="\n",
            ),
            reply("Which blank line should I remove?"),
        ]
    )
    plugins = [
        LocalWorkspace(root=tmp_path),
        FileTools(),
        WorkspaceSkills(SkillFiles(skills, versions), tmp_path),
    ]

    await Agent(model=model, plugins=plugins).run("Remove a blank line in both files.")

    results = [m for m in model.requests[-1].messages if isinstance(m, ToolMessage)]
    assert [result.status for result in results] == [ToolStatus.ERROR, ToolStatus.ERROR]
    assert note.read_bytes() == original
    assert skill.read_bytes() == original.replace(b"\n", b"\r\n")
    assert not versions.exists()


async def test_skill_changes_are_checked_versioned_and_never_bypassed(tmp_path):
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
        FileTools(),
        WorkspaceSkills(SkillFiles(skills, versions), tmp_path),
        Skills(bundle_skills),
    ]
    agent = Agent(model=model, plugins=plugins)

    async with agent.session() as session:
        await session.run("Tidy up the skills.")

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


async def test_an_edited_skill_reaches_the_conversation_without_changing_the_cached_prompt(
    tmp_path,
):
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

    async with agent.session() as session:
        await session.run("Spiel Musik.")
        await session.run("Danke.")

    before_edit, after_edit, follow_up = model.requests[-3:]
    assert after_edit.messages[: len(before_edit.messages)] == before_edit.messages
    assert follow_up.messages[: len(after_edit.messages)] == after_edit.messages
    updates = [
        message.text
        for message in after_edit.messages[len(before_edit.messages) :]
        if isinstance(message, SystemMessage)
    ]
    assert updates == [
        "Instructions from 'updated skill music':\n\nUse the requested room.\n",
        "Instructions from 'updated skill descriptions':\n\nmusic: Play music by room.",
    ]
    assert follow_up.messages[-1].text == "Danke."
