from shop.infrastructure.postgres import PostgresOrders


def place_order(order_id: str, prices: list[int]) -> int:
    """Store an order and return its total in cents."""
    total = sum(prices)
    PostgresOrders("postgresql://db/shop").save(order_id, total)
    return total
