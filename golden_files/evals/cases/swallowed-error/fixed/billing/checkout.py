from billing.gateway import CardDeclined, CardGateway


def pay(gateway: CardGateway, token: str, cents: int) -> bool:
    """Charge the card. Returns whether the payment went through."""
    try:
        gateway.charge(token, cents)
    except CardDeclined:
        return False
    return True
