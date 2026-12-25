from collections.abc import Callable


class Whereabouts:
    def __init__(self) -> None:
        self._room_id: str | None = None
        self._listeners: list[Callable[[str], object]] = []

    def locate(self, room_id: str | None) -> None:
        if room_id == self._room_id:
            return
        self._room_id = room_id
        if room_id is None:
            return
        for listener in tuple(self._listeners):
            listener(room_id)

    def subscribe(self, listener: Callable[[str], object]) -> Callable[[], None]:
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)
