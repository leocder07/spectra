class CardDeclined(Exception):
    """The issuer refused the charge."""


class CardGateway:
    """Client for the card processor."""

    def charge(self, token: str, cents: int) -> None:
        """Charge the card or raise CardDeclined."""
        raise NotImplementedError("calls the processor in production")
