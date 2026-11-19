from django.conf import settings
from django.db import models


class CalendarEntry(models.Model):
    """Təqvim admininin daxil etdiyi bayram, hüzn və əlamətdar günlər (ad günləri istifadəçilərdən götürülür)."""

    HOLIDAY = 'holiday'
    MOURNING = 'mourning'
    SIGNIFICANT = 'significant'
    KIND_CHOICES = [
        (HOLIDAY, 'Bayram'),
        (MOURNING, 'Hüzn günü'),
        (SIGNIFICANT, 'Əlamətdar gün'),
    ]

    date = models.DateField(db_index=True, verbose_name='Tarix')
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, verbose_name='Növ')
    title = models.CharField(max_length=255, verbose_name='Ad')
    organization = models.ForeignKey(
        'authentication.Organization', null=True, blank=True, on_delete=models.CASCADE,
        related_name='calendar_entries', verbose_name='Qurum',
        help_text='Boşdursa bütün qurumlara görünür.',
    )
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name='calendar_entries',
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('date', 'kind', 'id')
        verbose_name = 'Təqvim qeydi'
        verbose_name_plural = 'Təqvim qeydləri'

    def __str__(self):
        return f'{self.date} {self.get_kind_display()} — {self.title}'
