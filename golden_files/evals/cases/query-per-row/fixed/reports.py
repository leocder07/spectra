import sqlite3


def order_lines(connection: sqlite3.Connection) -> list[str]:
    """Return one line per order with the customer's name."""
    query = "SELECT o.id, c.name FROM orders o JOIN customers c ON c.id = o.customer_id"
    return [f"{order_id}: {name}" for order_id, name in connection.execute(query)]
