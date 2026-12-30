from doubles import Calculator, ScriptedPrompts, cara_host
from harnessed import Plugin, Skill, SkillSource, SkillTools
from harnessed.models import ToolMessage
from harnessed.testing import ScriptedModel, call, reply

from cara import run_channels


async def test_agent_uses_the_supplied_model_and_tool():
    replies: list[str] = []
    prompts = ScriptedPrompts("What is two plus three?", on_reply=replies.append)
    model = ScriptedModel([call(Calculator.add, left=2, right=3), reply("Five.")])
    calculator = Calculator()
    host = cara_host(model, plugins=[calculator], host_plugins=[prompts])

    await run_channels(host)

    assert replies == ["Five."]
    (result,) = [m for m in model.requests[1].messages if isinstance(m, ToolMessage)]
    assert result.text == "5"


async def test_agent_loads_a_skill_contributed_by_a_plugin(tmp_path):
    skill_dir = tmp_path / "greetings"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(
        "---\nname: greetings\ndescription: Find the local greeting.\n---\n"
        "Use greeting.txt for the greeting.\n",
        encoding="utf-8",
    )
    (skill_dir / "greeting.txt").write_text("Moin!", encoding="utf-8")

    class Greetings(Plugin):
        def skills(self) -> list[SkillSource]:
            skill = Skill.from_dir(skill_dir)
            return [skill]

    replies: list[str] = []
    prompts = ScriptedPrompts("What is the local greeting?", on_reply=replies.append)
    model = ScriptedModel(
        [
            call(SkillTools.load_skill, name="greetings"),
            call(SkillTools.read_skill_file, name="greetings", path="greeting.txt"),
            reply("Moin!"),
        ]
    )
    greetings = Greetings()
    host = cara_host(model, plugins=[greetings], host_plugins=[prompts])

    await run_channels(host)

    assert replies == ["Moin!"]
    loaded, resource = [
        message
        for message in model.requests[-1].messages
        if isinstance(message, ToolMessage)
    ]
    assert "Use greeting.txt for the greeting." in loaded.text
    assert resource.text == "Moin!"
