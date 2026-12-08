from django.contrib import admin

from .models import MealResponse, MenuComment, MenuDay, MenuItem


class MenuItemInline(admin.TabularInline):
    model = MenuItem
    extra = 0


@admin.register(MenuDay)
class MenuDayAdmin(admin.ModelAdmin):
    list_display = ('date', 'organization', 'note')
    list_filter = ('organization',)
    date_hierarchy = 'date'
    inlines = [MenuItemInline]


@admin.register(MealResponse)
class MealResponseAdmin(admin.ModelAdmin):
    list_display = ('menu_day', 'user', 'will_eat', 'updated_at')
    list_filter = ('will_eat',)


@admin.register(MenuComment)
class MenuCommentAdmin(admin.ModelAdmin):
    list_display = ('menu_day', 'author', 'created_at')
