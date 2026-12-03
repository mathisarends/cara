from abc import ABC, abstractmethod


class EchoCanceller(ABC):
    @abstractmethod
    def process(self, near_end: bytes, far_end: bytes) -> bytes: ...

    def reset(self) -> None:
        """Reset the filter history if the filter maintains one."""

    def reference_moved(self) -> None:
        """Note that the far end no longer lines up with the echo as it did."""
