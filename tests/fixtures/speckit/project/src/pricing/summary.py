"""The saving shown to the shopper."""


def saving(total: float, discounted: float) -> float:
    """Work out how much a discount saved.

    Args:
        total: The total before the discount.
        discounted: The total after it.

    Returns:
        The amount saved.
    """
    return round(total - discounted, 2)


def saving_line(amount: float) -> str:
    """Format the saving for the summary.

    Args:
        amount: The amount saved.

    Returns:
        The line to show.
    """
    return f"You saved {amount:.2f}"


def untyped(amount):
    return amount
