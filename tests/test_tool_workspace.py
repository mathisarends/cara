import asyncio
import json
import os

import pytest
from doubles import ScriptedPrompts
from harnessed.testing import ScriptedModel, call, mount_plugin, reply

from cara.agent import CaraAgent
from cara.tool_workspace import ToolWorkspace, WorkspaceRuntime, WorkspaceTools


def test_agent_can_list_jobs_without_starting_docker(tmp_path):
    workspace = ToolWorkspace(tmp_path)
    runtime = WorkspaceRuntime(workspace)
    tools = WorkspaceTools(workspace)
    model = ScriptedModel([call(WorkspaceTools.list_commands), reply("No jobs.")])
    prompts = ScriptedPrompts("What is running?")
    agent = CaraAgent(model, plugins=[tools], runtime_plugins=[runtime, prompts])
    asyncio.run(agent.run())
    assert model.requests[-1].messages[-1].text == "[]"
    assert not list(tmp_path.iterdir())


def test_rejects_package_options_and_build_fragments_before_starting(tmp_path):
    workspace = ToolWorkspace(tmp_path)
    for package in ["--purge", "./local.deb", "jq;id", "jq\nRUN touch /tmp/x"]:
        with pytest.raises(ValueError, match="Debian package names"):
            asyncio.run(workspace.install([package]))
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(
    os.environ.get("CARA_TEST_DOCKER") != "1", reason="requires Linux Docker"
)
def test_rebuild_process_and_skill_lifetimes(tmp_path):
    asyncio.run(_exercise_workspace(tmp_path))


async def _exercise_workspace(directory):
    workspace = ToolWorkspace(directory)
    recipe = WorkspaceTools(workspace)
    runtime = WorkspaceRuntime(workspace)
    async with mount_plugin(runtime):
        # Keep a process alive across a package change and a conversation switch.
        async with mount_plugin(recipe) as first:
            await first.start_command(["cat"])
        async with mount_plugin(recipe) as next_conversation:
            await _use_and_rebuild(directory, next_conversation)

    restarted = ToolWorkspace(directory)
    recipe = WorkspaceTools(restarted)
    runtime = WorkspaceRuntime(restarted)
    async with mount_plugin(runtime), mount_plugin(recipe) as tools:
        assert "sh scripts/tone" in await tools.workspace_skills("tone")
        assert (await tools.run_command(["sh", "scripts/tone"])).exit_code == 0
        assert (directory / "workspace" / "tone.mp3").stat().st_size > 0
        await tools.start_command(["sleep", "60"])
        jobs = await tools.list_commands()
        stopped = await tools.terminate_command(jobs[-1]["command_id"])
        assert stopped.status == "cancelled"

        foreground = asyncio.create_task(tools.run_command(["sleep", "60"]))
        async with asyncio.timeout(5):
            while not any(
                job["state"] == "running" for job in await tools.list_commands()
            ):
                await asyncio.sleep(0.02)
        foreground.cancel()
        with pytest.raises(asyncio.CancelledError):
            await foreground
        jobs = await tools.list_commands()
        assert jobs[-1]["state"] == "cancelled"


async def _use_and_rebuild(directory, next_conversation):
    (job,) = await next_conversation.list_commands()
    key = job["command_id"]
    installing = asyncio.create_task(next_conversation.install_packages(["ffmpeg"]))
    await next_conversation.write_command(key, "still here\n", eof=True)
    assert await installing == ["ffmpeg"]
    result = await next_conversation.read_command(key)
    assert result.exit_code == 0
    assert json.loads(result.text)["stdout"] == "still here\n"
    assert len(await next_conversation.list_commands()) == 1

    # Save a script and a valid skill using only model-visible operations.
    script = "ffmpeg -v error -f lavfi -i sine=duration=0.1 -y tone.mp3"
    document = (
        "---\nname: tone\ndescription: Generate a short MP3.\n---\nRun sh scripts/tone."
    )
    save = await next_conversation.run_command(
        [
            "sh",
            "-ec",
            'mkdir -p skills/tone; printf "%s\\n" "$1" > scripts/tone; printf "%s\\n" "$2" > skills/tone/SKILL.md',
            "sh",
            script,
            document,
        ]
    )
    assert save.exit_code == 0
    skills = await next_conversation.workspace_skills()
    assert {"name": "tone", "description": "Generate a short MP3."} in skills
    assert {entry["name"] for entry in skills} == {"huego", "sonoscli", "spoti", "tone"}
    for binary, skill, version in (
        ("spoti", "spoti", "0.3.0"),
        ("huego", "huego", "0.3.0"),
        ("sonos", "sonoscli", "0.3.6"),
    ):
        assert binary in await next_conversation.workspace_skills(skill)
        result = await next_conversation.run_command([binary, "--version"])
        assert result.exit_code == 0
        assert version in result.text
    local_skill = directory / "workspace" / "skills" / "spoti"
    local_skill.mkdir()
    (local_skill / "SKILL.md").write_text(
        "---\nname: spoti\ndescription: My Spotify workflow\n---\nUse my playlist.\n",
        encoding="utf-8",
    )
    skills = await next_conversation.workspace_skills()
    assert [entry["description"] for entry in skills if entry["name"] == "spoti"] == [
        "My Spotify workflow"
    ]
    assert "Use my playlist" in await next_conversation.workspace_skills("spoti")
    with pytest.raises(RuntimeError):
        await next_conversation.install_packages(["cara-package-that-does-not-exist"])
    assert json.loads((directory / "packages.json").read_text()) == ["ffmpeg"]
    assert (await next_conversation.run_command(["ffmpeg", "-version"])).exit_code == 0
    assert (await next_conversation.run_command(["sh", "-c", "exit 7"])).exit_code == 7
