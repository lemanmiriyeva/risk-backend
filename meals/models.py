"""
Gündəlik yemək menyusu.

  MenuDay      - qurum üçün bir günün menyusu (tarix unikaldır)
  MenuItem     - menyudakı yemək (şorba, əsas yemək, salat, desert ...)
  MealResponse - əməkdaşın "Yeyəcəyəm / Yeməyəcəyəm" cavabı (gün başına 1 cavab)
  MenuComment  - günün menyusuna şərh (YALNIZ struktur bölmə rəhbərləri yaza bilər)

Cavab vaxtı: menyunun tarixindən 1 gün əvvəl settings.MEALS_CUTOFF_HOUR:00-a qədər (Asia/Baku).
"""
from datetime import datetime, time, timedelta

from django.conf import settings
from django.db import models
from django.utils import timezone

from core.models import TimestampsModel


def cutoff_hour():
    return int(getattr(settings, 'MEALS_CUTOFF_HOUR', 15))


class MenuDay(TimestampsModel):
    organization = models.ForeignKey('authentication.Organization', on_delete=models.CASCADE, related_name='menu_days')
    date = models.DateField(db_index=True, verbose_name='Tarix')
    note = models.CharField(max_length=300, blank=True, default='', verbose_name='Günün qeydi')
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='+')

    class Meta:
        ordering = ('date',)
        verbose_name = 'Menyu günü'
        verbose_name_plural = 'Menyu günləri'
        constraints = [models.UniqueConstraint(fields=['organization', 'date'], name='meals_unique_day_per_org')]

    def __str__(self):
        return f'{self.organization_id} / {self.date}'

    @property
    def deadline(self):
        """Cavab vermə son vaxtı: tarixdən 1 gün əvvəl, cutoff saatında (yerli vaxtla)."""
        naive = datetime.combine(self.date - timedelta(days=1), time(hour=cutoff_hour()))
        return timezone.make_aware(naive, timezone.get_current_timezone())

    def is_open_for_responses(self, now=None):
        return (now or timezone.now()) < self.deadline


class MenuItem(models.Model):
    CAT_SOUP, CAT_MAIN, CAT_SIDE, CAT_SALAD = 'soup', 'main', 'side', 'salad'
    CAT_BREAD, CAT_DESSERT, CAT_DRINK = 'bread', 'dessert', 'drink'
    CATEGORY_CHOICES = [
        (CAT_SOUP, 'Şorba'), (CAT_MAIN, 'Əsas yemək'), (CAT_SIDE, 'Qarnir'), (CAT_SALAD, 'Salat'),
        (CAT_BREAD, 'Çörək / unlu'), (CAT_DESSERT, 'Desert'), (CAT_DRINK, 'İçki'),
    ]
    CATEGORY_ORDER = {c: i for i, (c, _) in enumerate(CATEGORY_CHOICES)}

    menu_day = models.ForeignKey(MenuDay, on_delete=models.CASCADE, related_name='items')
    category = models.CharField(max_length=10, choices=CATEGORY_CHOICES, default=CAT_MAIN)
    name = models.CharField(max_length=150, verbose_name='Yeməyin adı')
    calories = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name='Kalori (kkal)')
    is_vegetarian = models.BooleanField(default=False, verbose_name='Vegetarian')
    allergens = models.CharField(max_length=120, blank=True, default='', verbose_name='Allergenlər')
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ('order', 'id')
        verbose_name = 'Menyu mövqeyi'
        verbose_name_plural = 'Menyu mövqeləri'

    def __str__(self):
        return self.name


class MealResponse(models.Model):
    menu_day = models.ForeignKey(MenuDay, on_delete=models.CASCADE, related_name='responses')
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='meal_responses')
    will_eat = models.BooleanField()
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = 'Yemək cavabı'
        verbose_name_plural = 'Yemək cavabları'
        constraints = [models.UniqueConstraint(fields=['menu_day', 'user'], name='meals_one_response_per_user_day')]


class MenuComment(models.Model):
    menu_day = models.ForeignKey(MenuDay, on_delete=models.CASCADE, related_name='comments')
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name='meal_comments')
    body = models.TextField(max_length=1000)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ('created_at', 'id')
        verbose_name = 'Menyu şərhi'
        verbose_name_plural = 'Menyu şərhləri'
