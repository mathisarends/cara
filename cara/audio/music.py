from abc import ABC, abstractmethod


class MusicControl(ABC):
    """Optional audio output capability: steer the music the output plays."""

    @abstractmethod
    async def pause_music(self) -> None: ...

    @abstractmethod
    async def resume_music(self) -> None: ...

    @abstractmethod
    async def next_track(self) -> None: ...

    @abstractmethod
    async def previous_track(self) -> None: ...
