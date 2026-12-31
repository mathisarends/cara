from enum import StrEnum
from importlib.util import find_spec


class Extra(StrEnum):
    CAMERA = "camera"
    HUE = "hue"
    PRESENCE = "presence"
    SONOS = "sonos"
    TRACING = "tracing"
    TYPESAFE = "typesafe"
    VOICE_ID = "voice-id"


class MissingExtraError(RuntimeError):
    pass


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
        return False


_MODULES = {
    Extra.CAMERA: "cv2",
    Extra.HUE: "hueify",
    Extra.PRESENCE: "z2mify",
    Extra.SONOS: "sonosify",
    Extra.TRACING: "opentelemetry.sdk",
    Extra.TYPESAFE: "typesafe_sdk",
    Extra.VOICE_ID: "sherpa_onnx",
}
