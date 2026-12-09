from django import template

from .. import rules as R
from ..services import active_mandate

register = template.Library()


@register.simple_tag
def mandate_for(account):
    return active_mandate(account)


@register.filter
def describe_band(band):
    limit = "Above" if band["up_to"] is None else f"Up to {float(band['up_to']):,.2f}"
    return f"{limit}: {R.describe(band)}"
