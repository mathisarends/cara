from collections.abc import Mapping

from .errors import AudioDeviceError


def find_device(names: Mapping[int, str], wanted: str) -> int:
    folded = wanted.casefold()
    matches = [index for index, name in names.items() if folded in name.casefold()]
    exact = [index for index in matches if names[index].casefold() == folded]
    candidates = exact or matches
    if len(candidates) == 1:
        return candidates[0]
    if candidates:
        fitting = "; ".join(names[index] for index in candidates)
        raise AudioDeviceError(
            f"{wanted!r} fits several audio devices, use more of the name: {fitting}"
        )
    connected = "; ".join(names.values()) or "none"
    raise AudioDeviceError(
        f"No audio device matches {wanted!r}. Connected: {connected}. "
        "Restart Cara if you connected it just now."
    )
