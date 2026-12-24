from django.urls import path
from . import views

urlpatterns = [
    path('login/', views.login_view, name='login'),
    path('logout/', views.logout_view, name='logout'),

    # Users Management
    path('users/', views.users_list, name='users_list'),
    path('users/settings/', views.users_settings_view, name='users_settings'),
    path('users/add/', views.user_create, name='user_create'),
    path('users/create/', views.user_create, name='user_create_page'),
    path('users/<int:pk>/', views.user_detail, name='user_detail'),
    path('users/<int:pk>/edit/', views.user_edit, name='user_edit'),
    path('users/<int:pk>/reset-password/', views.user_reset_password, name='user_reset_password'),
    path('users/<int:pk>/toggle-status/', views.user_toggle_status, name='user_toggle_status'),
    path('users/<int:pk>/delete/', views.user_delete, name='user_delete'),
    path('users/<int:pk>/toggle-bypass-location/', views.user_toggle_bypass_location, name='user_toggle_bypass_location'),
    path('users/export/', views.users_export, name='users_export'),
    path('api/search-areas/', views.accounts_search_areas_api, name='accounts_search_areas_api'),
    path('api/search-bricks/', views.accounts_search_bricks_api, name='accounts_search_bricks_api'),

    # Roles & Permissions Management (SuperAdmin)
    path('roles/', views.roles_list, name='roles_list'),
    path('roles/export/', views.roles_export, name='roles_export'),
    path('roles/create/', views.role_create, name='role_create'),
    path('roles/<int:pk>/edit/', views.role_edit, name='role_edit'),
    path('roles/<int:pk>/duplicate/', views.role_duplicate, name='role_duplicate'),
    path('roles/<int:pk>/delete/', views.role_delete, name='role_delete'),

    # Security & Operations Audit Logs
    path('audit-logs/', views.audit_logs_list, name='audit_logs_list'),
    path('audit-logs/export/', views.audit_logs_export, name='audit_logs_export'),
    path('audit-logs/<int:pk>/detail/', views.audit_log_detail, name='audit_log_detail'),
]
