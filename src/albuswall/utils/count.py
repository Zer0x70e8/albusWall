# count: the monotonic id counter the tables and namespaces share.

from dataclasses import dataclass


@dataclass
class IdCounter:
    """Mutable, readable id sequence; ``-1`` means nothing issued yet."""

    current: int = -1  # highest id issued so far

    def issue(self) -> int:
        """Next id, and record it as the current one."""
        self.current += 1
        return self.current
