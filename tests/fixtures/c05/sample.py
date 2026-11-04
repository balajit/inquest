"""Golden Python fixture for parsing."""

import os
from helpers import connect as db_connect

CONSTANT = 42


class Repository:
    """Sample repository class."""

    kind = "primary"

    def __init__(self, dsn: str) -> None:
        self.dsn = dsn

    def find_user(self, user_id: int) -> str | None:
        """Look up a user by id."""
        if user_id <= 0:
            return None
        return f"user-{user_id}"

    @staticmethod
    def version() -> str:
        return "1.0"


def search(query: str) -> list[str]:
    """Module-level search helper."""
    repo = Repository("sqlite://")
    hit = repo.find_user(1)
    return [hit or query]


async def main() -> None:
    print(search("q"), os.name, db_connect, CONSTANT)
