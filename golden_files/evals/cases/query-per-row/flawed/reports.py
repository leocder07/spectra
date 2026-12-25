import sqlite3


def order_lines(connection: sqlite3.Connection) -> list[str]:
    """Return one line per order with the customer's name."""
    lines = []
    for order_id, customer_id in connection.execute("SELECT id, customer_id FROM orders"):
        row = connection.execute("SELECT name FROM customers WHERE id = ?", (customer_id,)).fetchone()
        lines.append(f"{order_id}: {row[0]}")
    return lines
