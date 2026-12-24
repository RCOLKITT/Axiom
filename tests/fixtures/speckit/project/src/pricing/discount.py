"""Discount arithmetic."""


def apply_discount(total: float, percent: float) -> float:
    """Reduce a total by a percentage.

    Args:
        total: The basket total.
        percent: The discount, from 0 to 100.

    Returns:
        The reduced total.

    Raises:
        ValueError: If percent is outside 0 to 100.

    Examples:
        >>> apply_discount(80.0, 25.0)
        60.0
    """
    if not 0 <= percent <= 100:
        raise ValueError("percent must be between 0 and 100")
    return round(total * (1 - percent / 100), 2)


def _round(value: float) -> float:
    return round(value, 2)
