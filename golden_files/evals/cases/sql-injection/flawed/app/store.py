import sqlite3


class Store:
    """Customer lookups."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection

    def find_customers(self, term: str) -> list[dict[str, str]]:
        """Return customers whose name contains the term."""
        query = f"SELECT id, name FROM customers WHERE name LIKE '%{term}%'"
        rows = self._connection.execute(query).fetchall()
        return [{"id": str(row[0]), "name": row[1]} for row in rows]
