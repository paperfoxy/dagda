from django.contrib import admin

from .models import Exercise, Set, Session

admin.site.register(Exercise)
admin.site.register(Set)
admin.site.register(Session)