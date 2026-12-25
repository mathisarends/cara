import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

from harnessed import Agent, Service
from harnessed.kernel import Scope
from harnessed.models import ModelStream, ToolMessage, UserMessage
from harnessed.testing import ScriptedModel, call, reply

from cara.extensions.skills import (
    SkillFiles,
    SkillReview,
    SkillReviewer,
    SkillReviewSettings,
    WorkspaceSkills,
)
from cara.extensions.skills.edits import SkillEdits
from cara.threads import ThreadStore


def test_idle_review_edits_a_loaded_skill_and_keeps_followup_pending(tmp_path):
    async def scenario():
        directory = tmp_path / "skills"
        skill = directory / "music" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        original = "---\nname: music\ndescription: Play music.\n---\nFind a speaker.\n"
        skill.write_bytes(original.encode())
        versions = tmp_path / "skill-review" / "versions"
        skill_files = SkillFiles(directory, versions)
        skills = WorkspaceSkills(skill_files, tmp_path)
        replies = [
            call("load_skill", name="music"),
            reply("Playing."),
            reply("Okay."),
            reply("Done."),
            reply("Paused."),
        ]
        live_model = ScriptedModel(replies)
        agent = Agent(model=live_model, plugins=[skills])
        checkpoint = tmp_path / "positions.json"
        reviewer_model = _PausedModel(
            [
                call("read_instructions", name="music"),
                call(
                    "edit_instructions",
                    name="music",
                    old="Find a speaker.",
                    new="Use the requested room.",
                ),
                reply("Updated."),
                reply("No change."),
            ]
        )
        async with ThreadStore(tmp_path / "threads.db") as store:
            thread_id = await store.start_thread()
            settings = SkillReviewSettings(idle_delay_seconds=0.15)
            reviewer = SkillReviewer(reviewer_model, store, skill_files)
            plugin = SkillReview(reviewer, settings, checkpoint)
            thread_store_service = Service(ThreadStore, store)
            async with agent.session(id=thread_id, store=store) as session:
                await session.run("Play music.")
                async with Scope() as scope:
                    await scope.install([thread_store_service, plugin], strict=True)
                    await session.run("I meant the kitchen.")
                    await asyncio.wait_for(reviewer_model.started.wait(), timeout=5)
                    await session.run("A new request during the review.")
                    reviewer_model.release.set()
                    await _wait_until_reviewed(store, checkpoint)
                    await session.run("Pause.")
        prompts = [_prompt(r) for r in reviewer_model.requests]
        assert "Play music." in prompts[0]
        assert "I meant the kitchen." in prompts[0]
        assert "load_skill" in prompts[0]
        assert "Find a speaker." in prompts[0]
        assert "A new request during the review." not in prompts[0]
        assert "A new request during the review." in prompts[-1]
        assert "I meant the kitchen." not in prompts[-1]
        assert len(prompts) == 4
        assert "Use the requested room." in skill.read_text()
        (backup,) = versions.glob("music/*.md")
        assert backup.read_bytes() == original.encode()
        (updated,) = [
            message.text
            for message in live_model.requests[-1].messages
            if "updated skill music" in message.text
        ]
        assert "Use the requested room." in updated

    asyncio.run(scenario())


def test_restart_catches_up_and_no_edit_advances_the_cursor(tmp_path):
    async def scenario():
        directory = tmp_path / "skills" / "music"
        directory.mkdir(parents=True)
        (directory / "SKILL.md").write_text(
            "---\nname: music\ndescription: Play music.\n---\n"
        )
        database = tmp_path / "threads.db"
        checkpoint = tmp_path / "positions.json"
        live_model = ScriptedModel([reply("Yes."), reply("Yes."), reply("Yes.")])
        agent = Agent(model=live_model)
        async with ThreadStore(database) as store:
            thread_id = await store.start_thread()
            async with agent.session(id=thread_id, store=store) as session:
                routine = UserMessage("Scheduled routine.")
                await session.run(routine)
                await session.run("First request.")
        settings = SkillReviewSettings(idle_delay_seconds=0.01)
        for followup in (False, True):
            model = ScriptedModel([reply("No change.")])
            async with ThreadStore(database) as store, Scope() as scope:
                if followup:
                    async with agent.session(id=thread_id, store=store) as session:
                        await session.run("Second request.")
                skill_files = SkillFiles(
                    tmp_path / "skills", tmp_path / "skill-review" / "versions"
                )
                reviewer = SkillReviewer(model, store, skill_files)
                plugin = SkillReview(reviewer, settings, checkpoint)
                thread_store_service = Service(ThreadStore, store)
                await scope.install([thread_store_service, plugin], strict=True)
                await _wait_until_reviewed(store, checkpoint)
            prompt = _prompt(model.requests[0])
            assert ("First request." in prompt) == (not followup)
            assert ("Second request." in prompt) == followup
            assert "Scheduled routine." not in prompt

    asyncio.run(scenario())


def test_review_preserves_a_concurrent_skill_edit_and_validates_frontmatter(tmp_path):
    async def scenario():
        skills = tmp_path / "skills"
        path = skills / "music" / "SKILL.md"
        path.parent.mkdir(parents=True)
        original = (
            "---\nname: music\ndescription: Play music.\n---\nOriginal instructions."
        )
        path.write_text(original, encoding="utf-8")
        model = ScriptedModel(
            [
                call("read_instructions", name="music"),
                reply("Read."),
                call("edit_instructions", name="music", old="Original", new="New"),
                call("read_instructions", name="music"),
                call(
                    "edit_instructions",
                    name="music",
                    old="name: music",
                    new="name: other",
                ),
                reply("Finished."),
            ]
        )
        editor = SkillEdits(SkillFiles(skills, tmp_path / "versions"))
        agent = Agent(model=model, plugins=[editor])
        async with agent.session() as session:
            await session.run("Read the skill.")
            changed = original + " A user addition."
            path.write_text(changed, encoding="utf-8")
            await session.run("Edit the skill.")
        errors = [
            m.text
            for m in model.requests[-1].messages
            if isinstance(m, ToolMessage) and m.is_error
        ]
        assert len(errors) == 2
        assert "changed since" in errors[0]
        assert "Skill name must match" in errors[1]
        assert path.read_text(encoding="utf-8") == changed

    asyncio.run(scenario())


class _PausedModel(ScriptedModel):
    def __init__(self, responses):
        super().__init__(responses)
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    @asynccontextmanager
    async def stream(  # pyright: ignore[reportIncompatibleMethodOverride] -- harnessed leaves ScriptedModel.stream unannotated
        self, request
    ) -> AsyncGenerator[ModelStream]:
        self.started.set()
        await asyncio.wait_for(self.release.wait(), timeout=5)
        async with super().stream(request) as stream:
            yield stream


async def _wait_until_reviewed(store: ThreadStore, checkpoint: Path):
    (thread,) = await store.idle_threads()
    async with asyncio.timeout(5):
        while _reviewed_through(checkpoint, thread.thread_id) != thread.through:
            await asyncio.sleep(0.01)


def _reviewed_through(checkpoint: Path, thread_id: str) -> str | None:
    if not checkpoint.exists():
        return None
    return json.loads(checkpoint.read_text()).get(thread_id)


def _prompt(request):
    return next(m.text for m in request.messages if isinstance(m, UserMessage))
