import hashlib
import shutil
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import NamedTemporaryFile, TemporaryDirectory

from harnessed.errors import ConfigError
from harnessed.skills.files import read_skill
from harnessed.tools import ToolError

SKILL_FILE = "SKILL.md"


def patch_skill(original: bytes, old: str, new: str) -> str:
    text = original.decode("utf-8").replace("\r\n", "\n")
    old = old.replace("\r\n", "\n")
    first = text.find(old)
    if not old or first < 0 or text.find(old, first + 1) >= 0:
        raise ToolError(
            "The old passage must occur exactly once. Read the file and quote "
            "a unique passage."
        )
    updated = text.replace(old, new.replace("\r\n", "\n"), 1)
    if b"\r\n" in original:
        updated = updated.replace("\n", "\r\n")
    return updated


class SkillFiles:
    def __init__(self, skills_directory: Path, versions_directory: Path) -> None:
        self._skills_directory = skills_directory.resolve()
        self._versions_directory = versions_directory

    @property
    def skills_directory(self) -> Path:
        return self._skills_directory

    def names(self) -> tuple[str, ...]:
        paths = self._skills_directory.glob(f"*/{SKILL_FILE}")
        names = sorted(path.parent.name for path in paths)
        return tuple(names)

    def read(self, name: str, file_path: str = SKILL_FILE) -> bytes:
        path = self._existing_file(name, file_path)
        return path.read_bytes()

    def create(self, name: str, content: str) -> None:
        directory = self._skills_directory / name
        if directory.exists():
            raise ToolError(f"A workspace skill called {name} already exists.")
        encoded = content.encode("utf-8")
        _check_instructions(name, encoded)
        directory.mkdir(parents=True)
        _replace_atomically(directory / SKILL_FILE, encoded)

    def write(
        self,
        name: str,
        file_path: str,
        content: bytes,
        *,
        expected: bytes | None = None,
    ) -> bytes | None:
        directory = self._skill_directory(name)
        path = _inside(directory, file_path)
        if path.name == SKILL_FILE and path.parent == directory:
            _check_instructions(name, content)
        previous = path.read_bytes() if path.is_file() else None
        if expected is not None and previous != expected:
            raise ToolError("The skill changed since you read it. Read it again.")
        if previous is not None:
            self._keep(name, path, previous)
        path.parent.mkdir(parents=True, exist_ok=True)
        _replace_atomically(path, content)
        return previous

    def remove(self, name: str, file_path: str) -> None:
        path = self._existing_file(name, file_path)
        if path == self._skill_directory(name) / SKILL_FILE:
            raise ToolError("SKILL.md cannot be removed; delete the whole skill.")
        self._keep(name, path, path.read_bytes())
        path.unlink()

    def delete(self, name: str) -> None:
        directory = self._skill_directory(name)
        for path in sorted(directory.rglob("*")):
            if path.is_file() and not path.is_symlink():
                self._keep(name, path, path.read_bytes())
        shutil.rmtree(directory)

    def _existing_file(self, name: str, file_path: str) -> Path:
        directory = self._skill_directory(name)
        path = _inside(directory, file_path)
        if not path.is_file():
            raise ToolError(f"The skill {name} has no file {file_path}.")
        return path

    def _skill_directory(self, name: str) -> Path:
        directory = self._skills_directory / name
        if directory.resolve() != directory or not (directory / SKILL_FILE).is_file():
            raise ToolError(f"Unknown editable workspace skill: {name}")
        return directory

    def _keep(self, name: str, path: Path, content: bytes) -> None:
        digest = hashlib.sha256(content).hexdigest()
        version = self._versions_directory / name / f"{digest}{path.suffix}"
        if version.exists():
            return
        version.parent.mkdir(parents=True, exist_ok=True)
        _replace_atomically(version, content)


def _check_instructions(name: str, content: bytes) -> None:
    with TemporaryDirectory() as temporary:
        directory = Path(temporary) / name
        directory.mkdir()
        (directory / SKILL_FILE).write_bytes(content)
        try:
            read_skill(directory)
        except ConfigError as error:
            raise ToolError(str(error)) from error


def _inside(directory: Path, file_path: str) -> Path:
    parts = PurePosixPath(file_path.replace("\\", "/")).parts
    absolute = file_path.startswith(("/", "\\")) or PureWindowsPath(file_path).drive
    if absolute or not parts or ".." in parts:
        raise ToolError("Skill file paths must stay inside the skill's folder.")
    path = directory.joinpath(*parts)
    if not path.resolve().is_relative_to(directory):
        raise ToolError("Skill file paths must stay inside the skill's folder.")
    return path


def _replace_atomically(path: Path, content: bytes) -> None:
    with NamedTemporaryFile(dir=path.parent, delete=False) as temporary:
        temporary.write(content)
    written = Path(temporary.name)
    try:
        written.replace(path)
    except BaseException:
        written.unlink(missing_ok=True)
        raise
