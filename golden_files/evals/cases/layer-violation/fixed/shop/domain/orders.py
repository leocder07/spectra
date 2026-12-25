from typing import Protocol


class Orders(Protocol):
    """Where orders are kept."""

    def save(self, order_id: str, total_cents: int) -> None:
        """Persist one order."""


def place_order(orders: Orders, order_id: str, prices: list[int]) -> int:
    """Store an order and return its total in cents."""
    total = sum(prices)
    orders.save(order_id, total)
    return total
