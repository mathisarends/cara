from pathlib import Path

from harnessed import SystemPrompt
from harnessed.plugins import Filesystem, LocalWorkspace


class _Memory(Filesystem):
    def instructions(self) -> SystemPrompt:
        return SystemPrompt(
            "This filesystem is your persistent memory across conversations. "
            "For questions about 'here' or 'near me', read location.txt. If the file "
            "is missing or empty, ask the user which town or postcode the device is in "
            "and wait for the answer. Save the location they give you in location.txt "
            "using write_file, then continue with their original question. "
            "Update the file when the user tells you the device has moved. "
            "Use a place named for a one-off question just for that question. "
            "For local opening hours, check the date and the specific branch's published hours."
        )


def memory_plugins(directory: Path) -> tuple[LocalWorkspace, Filesystem]:
    workspace = LocalWorkspace(directory)
    memory = _Memory(name="Filesystem")
    return workspace, memory
