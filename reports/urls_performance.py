from django.urls import path
from . import views_performance

urlpatterns = [
    path('', views_performance.performance_overview, name='performance_root'),
    path('overview/', views_performance.performance_overview, name='performance_overview'),
    path('overview/export/', views_performance.performance_overview_export, name='performance_overview_export'),
    path('overview/accounts-api/', views_performance.performance_overview_accounts_api, name='performance_overview_accounts_api'),
    path('overview/unsuccessful-visits-api/', views_performance.performance_overview_unsuccessful_visits_api, name='performance_overview_unsuccessful_visits_api'),
    path('overview/contacts-search/', views_performance.performance_contacts_search_api, name='performance_contacts_search_api'),
]
