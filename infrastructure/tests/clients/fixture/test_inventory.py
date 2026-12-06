# SPDX-License-Identifier: AGPL-3.0-or-later
import pytest

from inventory import restock, total_value


def items():
    return [
        {"name": "bolt", "price": 0.25, "quantity": 40},
        {"name": "nut", "price": 0.1, "quantity": 100},
    ]


def test_total_value():
    assert total_value(items()) == pytest.approx(20.0)
    assert total_value([]) == 0


def test_restock():
    stock = items()
    assert restock(stock, "bolt", 10)["quantity"] == 50
    assert stock[0]["quantity"] == 50
    with pytest.raises(KeyError):
        restock(stock, "washer", 1)
