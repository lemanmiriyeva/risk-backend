from rest_framework import serializers

from .models import CalendarEntry


class CalendarEntrySerializer(serializers.ModelSerializer):
    kind_label = serializers.CharField(source='get_kind_display', read_only=True)

    class Meta:
        model = CalendarEntry
        fields = ('id', 'date', 'kind', 'kind_label', 'title', 'organization')
        read_only_fields = ('id',)
