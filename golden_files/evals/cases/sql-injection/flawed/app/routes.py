from app.store import Store


def search(store: Store, params: dict[str, str]) -> list[dict[str, str]]:
    """Handle GET /customers?q=<term>."""
    return store.find_customers(params.get("q", ""))
