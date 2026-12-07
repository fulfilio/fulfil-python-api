"""
A decimal amount with a currency, as returned by ``MoneyType`` fields.
"""

from decimal import Decimal
from functools import total_ordering

from babel.numbers import LC_NUMERIC, format_currency


@total_ordering
class Money:
    __slots__ = ("amount", "currency")

    def __init__(self, amount, currency):
        self.amount = Decimal(amount)
        self.currency = currency

    def __repr__(self):
        return f"{self.currency} {self.amount}"

    def __str__(self):
        return f"{self.currency} {self.amount:,.2f}"

    def __eq__(self, other):
        if not isinstance(other, Money):
            return NotImplemented
        return (self.amount, self.currency) == (other.amount, other.currency)

    def __hash__(self):
        return hash((self.amount, self.currency))

    def __lt__(self, other):
        if not isinstance(other, Money):
            return NotImplemented
        if other.currency != self.currency:
            raise ValueError(f"cannot compare {self.currency} with {other.currency}")
        return self.amount < other.amount

    def format(self, locale=LC_NUMERIC, **kwargs):
        """Locale-aware formatting; kwargs go to babel's format_currency."""
        return format_currency(self.amount, self.currency, locale=locale, **kwargs)
