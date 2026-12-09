"""Each business app registers the kinds of request it owns and how to execute them once approved."""

from dataclasses import dataclass
from typing import Callable, Optional


@dataclass(frozen=True)
class Kind:
    code: str
    label: str
    approve_perm: str
    executor: Callable  # (approval_request, checker, http_request) -> result reference (str)
    icon: str = "clipboard"
    # Called after a rejection, or after an approval whose execution failed and was rolled back, so the
    # owning app can update its own record (which the rollback left untouched). (approval_request) -> None
    on_not_executed: Optional[Callable] = None


KINDS: dict[str, Kind] = {}


def register(code, label, approve_perm, executor, icon="clipboard", on_not_executed=None):
    KINDS[code] = Kind(code, label, approve_perm, executor, icon, on_not_executed)
