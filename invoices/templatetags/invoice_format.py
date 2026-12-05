from django import template

from invoices.models import format_decimal

register = template.Library()


@register.filter
def invoice_amount(value):
    """Money/quantity with up to six decimals, trailing zeros trimmed.

    The columns now store six places, so the raw value would print as
    "100.000000". This keeps "100.00" and shows "12.123456" in full — never
    fewer than two decimals, never a rounded-away place the user entered.
    """
    return format_decimal(value)
