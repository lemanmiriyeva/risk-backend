from django.urls import path

from . import views

urlpatterns = [
    path('me/', views.MeView.as_view()),
    path('risks/', views.RiskListView.as_view()),
    path('owners/', views.OwnerListView.as_view()),
    path('controls/', views.ControlListView.as_view()),
    path('controls/<int:pk>/', views.ControlDetailView.as_view()),
    path('controls/<int:pk>/risks/', views.ControlRisksView.as_view()),
    path('campaigns/', views.CampaignListView.as_view()),
    path('campaigns/<int:pk>/', views.CampaignDetailView.as_view()),
    path('campaigns/<int:pk>/close/', views.CampaignCloseView.as_view()),
    path('campaigns/<int:pk>/assessments/', views.CampaignAssessmentsView.as_view()),
    path('campaigns/<int:pk>/risks/', views.CampaignRisksView.as_view()),
    path('assessments/<int:pk>/', views.AssessmentDetailView.as_view()),
    path('assessments/<int:pk>/submit/', views.AssessmentSubmitView.as_view()),
    path('assessments/<int:pk>/validate/', views.AssessmentValidateView.as_view()),
    path('assessments/<int:pk>/evidence/', views.AssessmentEvidenceView.as_view()),
    path('evidence/<int:pk>/', views.EvidenceDetailView.as_view()),
    path('evidence/<int:pk>/download/', views.EvidenceDownloadView.as_view()),
    path('snapshots/<int:pk>/expert/', views.SnapshotExpertView.as_view()),
    path('template/', views.ExcelTemplateView.as_view()),
    path('import/', views.ExcelImportView.as_view()),
]
