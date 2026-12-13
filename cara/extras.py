from enum import StrEnum
from importlib.util import find_spec


class Extra(StrEnum):
    """An optional dependency group in pyproject.toml, for one integration."""

    CAMERA = "camera"
    HUE = "hue"
    LOCAL_COMMANDS = "local-commands"
    RECORDINGS = "recordings"
    SONOS = "sonos"
    SPEAKERS = "speakers"
    SPOTIFY = "spotify"
    TRACING = "tracing"
    TYPESAFE = "typesafe"


class MissingExtraError(RuntimeError):
    """cara.yml turns on an integration whose extra is not installed."""


def require_extra(extra: Extra, feature: str) -> None:
    if not installed(extra):
        raise MissingExtraError(
            f"Install the {extra.value!r} extra for {feature}: "
            f"uv sync --extra {extra.value}"
        )


def installed(extra: Extra) -> bool:
    try:
        return find_spec(_MODULES[extra]) is not None
    except ModuleNotFoundError:
        # The parent package of a dotted module name is missing as well.
        return False


# The module each extra brings; it is present exactly when the extra is installed.
_MODULES = {
    Extra.CAMERA: "cv2",
    Extra.HUE: "hueify",
    Extra.LOCAL_COMMANDS: "vosk",
    Extra.RECORDINGS: "minio",
    Extra.SONOS: "sonosify",
    Extra.SPEAKERS: "sherpa_onnx",
    Extra.SPOTIFY: "spotifyify",
    Extra.TRACING: "opentelemetry.sdk",
    Extra.TYPESAFE: "typesafe_sdk",
}
