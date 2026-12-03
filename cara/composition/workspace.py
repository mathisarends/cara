from harnessed import Plugin
from harnessed.plugins import Filesystem, LocalWorkspace

from cara.extensions.bundles import BundleLibrary, Bundles
from cara.extensions.commands import Commands
from cara.extensions.guardrails import AllowedPrograms, GuardrailSettings
from cara.extensions.skill_review import SkillReview, SkillReviewer, WorkspaceSkills

from .contribution import Contribution
from .core import Core


def workspace(core: Core) -> Contribution:
    """Let Cara work with the files, programs, skills and bundles of her workspace."""
    paths = core.paths
    # Skills are workspace files that Cara can read and edit. Harnessed rejects
    # a missing skill folder, so an empty workspace starts with an empty one.
    paths.skills.mkdir(parents=True, exist_ok=True)
    # Bundles package skills, MCP servers, programs and plugins that Cara can
    # enable while she runs; the enabled ones return in every conversation.
    paths.bundles.mkdir(exist_ok=True)
    bundle_library = BundleLibrary(paths.bundles, paths.enabled_bundles)
    skill_reviewer = SkillReviewer(core.switchable_model, core.thread_store, paths.root)
    skill_review = SkillReview(
        skill_reviewer,
        core.thread_store,
        core.settings.skill_review,
        paths.skill_review_positions,
    )
    return Contribution(
        runtime=(skill_review,),
        shared=(
            LocalWorkspace(root=paths.root),
            Filesystem(),
            Commands(),
            *_program_guardrails(core.settings.guardrails),
            WorkspaceSkills(paths.skills, paths.skill_versions),
            Bundles(bundle_library),
        ),
    )


def _program_guardrails(guardrail_settings: GuardrailSettings) -> list[Plugin]:
    allowed_programs = guardrail_settings.allowed_programs
    if allowed_programs is None:
        return []
    allowed_programs_guardrail = AllowedPrograms(allowed_programs)
    return [allowed_programs_guardrail]
