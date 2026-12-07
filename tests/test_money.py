from decimal import Decimal

import pytest
from babel.numbers import format_currency

from fulfil_client.money import Money


def test_basics():
    m = Money("1234.5", "USD")
    assert m.amount == Decimal("1234.5")
    assert m.currency == "USD"
    assert str(m) == "USD 1,234.50"
    assert repr(m) == "USD 1234.5"
    assert m == Money(Decimal("1234.50"), "USD")
    assert m != Money("1234.5", "EUR")
    assert m != 1234.5
    assert hash(m) == hash(Money("1234.5", "USD"))


@pytest.mark.parametrize("locale", ["en_US", "fr_FR", "de_DE"])
def test_format_matches_babel(locale):
    m = Money("1234.567", "EUR")
    expected = format_currency(Decimal("1234.567"), "EUR", locale=locale)
    assert m.format(locale) == expected


def test_ordering():
    a, b = Money("1", "USD"), Money("2", "USD")
    assert a < b and a <= b and b > a and b >= a
    assert a <= Money("1.00", "USD") >= a
    assert max(b, a) == b


def test_ordering_currency_mismatch():
    with pytest.raises(ValueError):
        Money("1", "USD") < Money("2", "EUR")


@pytest.mark.parametrize("other", [1, Decimal("1"), "1"])
def test_ordering_and_arithmetic_need_money(other):
    with pytest.raises(TypeError):
        Money("1", "USD") < other
    with pytest.raises(TypeError):
        Money("1", "USD") + other
