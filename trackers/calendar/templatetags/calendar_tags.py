from django import template
from django.utils.html import format_html_join
from django.utils.safestring import mark_safe

from trackers.calendar.models import Category

register = template.Library()


@register.simple_tag
def category_css():
    """Each category's colours as a class (Ben, 8 Dec: colours are the person's own)."""
    rules = format_html_join(
        " ",
        ".{} {{ {} }} .k2-c{} {{ {} }} .k3-c{} {{ {} }}",
        ((c.kclass, c.css, c.pk, c.css2[0], c.pk, c.css2[1]) for c in Category.objects.all()),
    )
    return mark_safe(
        "<style>.k-none { --kc: hsl(40 12% 62%); --st: hsl(40 22% 84%); } " + rules + "</style>"
    )
