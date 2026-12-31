from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from .worker import Worker

if TYPE_CHECKING:
    from harnessed import Plugin


@dataclass(frozen=True, slots=True)
class Integration:
    name: str
    workers: tuple[Worker, ...] = ()
    plugins: tuple[Plugin, ...] = ()
