from django import template

from dagda.segments import seven_seg

register = template.Library()


@register.filter
def segdigits(value, width=4):
    """A kcal (or any) value as seven-segment cells for templates/includes/sevenseg.html."""
    try:
        return seven_seg(round(float(value or 0)), int(width))
    except (TypeError, ValueError):
        return seven_seg(0, int(width))
