"""Custom exceptions for git-ghost."""


class GhostError(Exception):
    """Base exception for git-ghost."""


class RepoNotFoundError(GhostError):
    """Raised when the path is not a git repository."""


class IndexError_(GhostError):
    """Raised when the ghost index is in an invalid state."""


class CommitError(GhostError):
    """Raised when commit creation fails."""


class PushError(GhostError):
    """Raised when push fails."""
