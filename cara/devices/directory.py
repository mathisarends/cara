from collections.abc import Callable, Mapping
from typing import Annotated

from pydantic import StringConstraints

type DeviceName = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,64}$")]


class DeviceDirectory[T]:
    def __init__(self) -> None:
        self._nodes: dict[str, Callable[[], Mapping[DeviceName, T]]] = {}

    def register(
        self, node_id: str, inventory: Callable[[], Mapping[DeviceName, T]]
    ) -> None:
        if node_id in self._nodes:
            raise ValueError(f"Duplicate device node {node_id!r}")
        self._nodes[node_id] = inventory

    def available(self) -> dict[str, T]:
        devices: dict[str, T] = {}
        for node_id, inventory in self._nodes.items():
            for name, device in inventory().items():
                devices[f"{node_id}.{name}"] = device
        return devices
