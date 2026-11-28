from django.urls import path
from . import views_reports

urlpatterns = [
    path('', views_reports.reports_hub, name='reports_hub'),
    path('contacts-search/', views_reports.reports_contacts_search_api, name='reports_contacts_search_api'),
    path('<slug:slug>/', views_reports.report_detail, name='report_detail'),
    path('<slug:slug>/export/', views_reports.report_export, name='report_export'),
]
