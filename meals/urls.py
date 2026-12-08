from django.urls import path

from . import views

urlpatterns = [
    path('week/', views.WeekView.as_view()),
    path('respond/', views.BulkRespondView.as_view()),
    path('days/', views.DayCreateView.as_view()),
    path('days/<int:pk>/', views.DayDetailView.as_view()),
    path('days/<int:pk>/response/', views.RespondView.as_view()),
    path('days/<int:pk>/comments/', views.CommentsView.as_view()),
    path('days/<int:pk>/copy/', views.DayCopyView.as_view()),
    path('comments/<int:pk>/', views.CommentDetailView.as_view()),
    path('admin/report/', views.ReportView.as_view()),
    path('admin/report/export/', views.ReportExportView.as_view()),
    path('admin/template/', views.MenuTemplateView.as_view()),
    path('admin/import/', views.MenuImportView.as_view()),
]
