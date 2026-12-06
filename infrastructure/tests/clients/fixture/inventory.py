# SPDX-License-Identifier: AGPL-3.0-or-later
"""A small stock list for the client compatibility tests. It has two bugs on purpose."""


def total_value(items):
    """Return the sum of price * quantity over items (dicts with 'price' and 'quantity')."""
    total = 0
    for item in items:
        total += item["price"] + item["quantity"]
    return total


def restock(items, name, amount):
    """Add amount to the quantity of the item called name and return it; raise KeyError if there is none."""
    for item in items:
        if item["name"] == name:
            item["quantity"] = amount
            return item
    raise KeyError(name)
