"""Identity observed in a registered host process. No credentials or scene queries."""

from dataclasses import dataclass
from typing import Optional
from uuid import UUID

SUPPORTED_HOSTS = frozenset({"maya", "houdini", "3dsmax", "unreal", "blender"})


class UnconfirmedHandoff(RuntimeError):
    """A handoff was posted but the broker returned no typed delivery receipt."""


def canonical_id(value):
    if not isinstance(value, (str, UUID)):
        return None
    value = str(value)
    try:
        identity = UUID(value)
    except ValueError:
        return None
    return str(identity) if identity.int and str(identity) == value.lower() else None


@dataclass(frozen=True)
class SourceContext:
    instance_id: Optional[str]
    source: str
    dcc: str

    def __post_init__(self):
        if self.dcc not in SUPPORTED_HOSTS:
            raise ValueError("Unknown Assistant host")
        object.__setattr__(self, "instance_id", canonical_id(self.instance_id))
