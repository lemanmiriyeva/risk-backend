from django.urls import path, include

urlpatterns = [
    path('authentication/', include('authentication.urls')),
    path('', include('core.urls')),
    path('risk/', include('risk.urls')),
    path('activity-logs/', include('activity_logs.urls')),
    path('inventory/', include('inventory.urls')),
    path('attendance-permissions/', include('attendance_permissions.urls')),
    path('notifications/', include('notifications.urls')),

    path('operations/', include('operations.urls')),
    path('bulletin/', include('bulletin.urls')),
    path('structure/', include('structure.urls')),
    path('meals/', include('meals.urls')),
    path('agenda/', include('agenda.urls')),
    path('trainings/', include('trainings.urls')),
    path('rcsa/', include('rcsa.urls')),
    path('tickets/', include('tickets.urls')),

]