from enum import StrEnum
from importlib.util import find_spec


class Extra(StrEnum):
    CAMERA = "camera"
    HUE = "hue"
    OPENAI_LIVE = "openai-live"
    PRESENCE = "presence"
    SONOS = "sonos"
    SPEAKERS = "speakers"
    TRACING = "tracing"
    TYPESAFE = "typesafe"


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
    Extra.OPENAI_LIVE: "aiortc",
    Extra.PRESENCE: "z2mify",
    Extra.SONOS: "sonosify",
    Extra.SPEAKERS: "sherpa_onnx",
    Extra.TRACING: "opentelemetry.sdk",
    Extra.TYPESAFE: "typesafe_sdk",
}
