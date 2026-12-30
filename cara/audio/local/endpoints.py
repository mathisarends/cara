import sys
from enum import Enum, auto
from functools import cache
from typing import Any

if sys.platform == "win32":
    import ctypes
    from _ctypes import COMError
    from ctypes import wintypes

    import comtypes
    from pycaw.constants import EDataFlow, ERole
    from pycaw.pycaw import AudioUtilities

_QUERY_ENDPOINT_ID = 0x0800 + 17
_QUERY_ENDPOINT_ID_BYTES = 0x0800 + 18


class Direction(Enum):
    INPUT = auto()
    OUTPUT = auto()


def default_endpoint(direction: Direction) -> str | None:
    if sys.platform != "win32":
        return None
    comtypes.CoInitialize()
    is_input = direction is Direction.INPUT
    flow = EDataFlow.eCapture if is_input else EDataFlow.eRender
    enumerator: Any = AudioUtilities.GetDeviceEnumerator()
    try:
        endpoint = enumerator.GetDefaultAudioEndpoint(flow.value, ERole.eConsole.value)
        return endpoint.GetId()
    except COMError:
        return None


@cache
def endpoint_name(endpoint_id: str) -> str | None:
    if sys.platform != "win32":
        return None
    comtypes.CoInitialize()
    enumerator: Any = AudioUtilities.GetDeviceEnumerator()
    try:
        endpoint = enumerator.GetDevice(endpoint_id)
    except COMError:
        return None
    device = AudioUtilities.CreateDevice(endpoint)
    return device.FriendlyName if device is not None else None


def wave_endpoints(direction: Direction) -> list[str]:
    if sys.platform != "win32":
        return []
    winmm = ctypes.WinDLL("winmm")
    is_input = direction is Direction.INPUT
    count = winmm.waveInGetNumDevs if is_input else winmm.waveOutGetNumDevs
    query = winmm.waveInMessage if is_input else winmm.waveOutMessage
    pointer = ctypes.c_size_t
    query.argtypes = [pointer, wintypes.UINT, pointer, pointer]
    endpoints = []
    for device in range(count()):
        size = wintypes.ULONG(0)
        query(device, _QUERY_ENDPOINT_ID_BYTES, ctypes.addressof(size), 0)
        characters = size.value // ctypes.sizeof(wintypes.WCHAR)
        endpoint_id = ctypes.create_unicode_buffer(characters + 1)
        query(device, _QUERY_ENDPOINT_ID, ctypes.addressof(endpoint_id), size.value)
        endpoints.append(endpoint_id.value)
    return endpoints
