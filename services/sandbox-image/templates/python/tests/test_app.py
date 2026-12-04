# SPDX-License-Identifier: 0BSD
from app import greet


def test_greet():
    assert greet("Virelo") == "Hello, Virelo!"
