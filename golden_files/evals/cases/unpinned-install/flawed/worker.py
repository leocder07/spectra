import httpx


def ping(url: str) -> int:
    """Return the status code of a health check."""
    return httpx.get(url, timeout=5).status_code
