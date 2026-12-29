"""git-ghost: Atomic, working-tree-free git commits using plumbing commands."""

__version__ = "1.1.1"

from .errors import GhostError
from .ghost import GhostIndex

__all__ = ["GhostError", "GhostIndex", "__version__"]
