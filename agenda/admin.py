from django.contrib import admin

from .models import CalendarEntry


@admin.register(CalendarEntry)
class CalendarEntryAdmin(admin.ModelAdmin):
    list_display = ('date', 'kind', 'title', 'organization')
    list_filter = ('kind',)
    search_fields = ('title',)
