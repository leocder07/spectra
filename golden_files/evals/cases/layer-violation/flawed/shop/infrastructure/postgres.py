class PostgresOrders:
    """Order storage backed by Postgres."""

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def save(self, order_id: str, total_cents: int) -> None:
        """Persist one order."""
        raise NotImplementedError("connects to Postgres in production")
