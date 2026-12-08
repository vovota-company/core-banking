"""Each business app registers the kinds of request it owns and how to execute them once approved."""

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class Kind:
    code: str
    label: str
    approve_perm: str
    executor: Callable  # (approval_request, checker, http_request) -> result reference (str)
    icon: str = "clipboard"


KINDS: dict[str, Kind] = {}


def register(code, label, approve_perm, executor, icon="clipboard"):
    KINDS[code] = Kind(code, label, approve_perm, executor, icon)
