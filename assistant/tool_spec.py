from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Tool:
    run: Callable
    apply: Callable | None = None
    parameters: dict | None = None
    description: str = ''
    prelock: Callable | None = None
