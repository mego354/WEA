from django.urls import path
from . import views
from . import approvals_views

urlpatterns = [
    # Approvals & Management
    path('approvals/', approvals_views.approvals_hub, name='approvals_hub'),

    # Agenda (جدول الاعمال)
    path('agenda/', views.agenda_view, name='agenda'),
    path('agenda/todos/add/', views.agenda_todo_add, name='agenda_todo_add'),
    path('agenda/todos/<int:pk>/toggle/', views.agenda_todo_toggle, name='agenda_todo_toggle'),
    path('agenda/todos/<int:pk>/delete/', views.agenda_todo_delete, name='agenda_todo_delete'),
    # Agreements
    path('agreements/', views.agreements_list, name='agreements_list'),
    path('agreements/bulk-status/', views.agreements_bulk_status, name='agreements_bulk_status'),
    path('agreements/create/', views.agreement_create, name='agreement_create'),
    path('agreements/export/', views.agreements_export, name='agreements_export'),
    path('agreements/<int:pk>/', views.agreement_detail, name='agreement_detail'),
    path('agreements/<int:pk>/pdf/', views.agreement_pdf, name='agreement_pdf'),
    path('agreements/<int:pk>/edit/', views.agreement_edit, name='agreement_edit'),
    path('agreements/<int:pk>/delete/', views.agreement_delete, name='agreement_delete'),
    path('agreements/<int:pk>/action/<str:action>/', views.agreement_action, name='agreement_action'),

    # Planned Visits
    path('planned-visits/', views.planned_visits_list, name='planned_visits_list'),
    path('planned-visits/api/search-areas/', views.planned_visits_search_areas_api, name='planned_visits_search_areas_api'),
    path('planned-visits/api/search-bricks/', views.planned_visits_search_bricks_api, name='planned_visits_search_bricks_api'),
    path('planned-visits/add-item/', views.planned_visit_add_item, name='planned_visit_add_item'),
    path('planned-visits/bulk-add/', views.planned_visits_bulk_add, name='planned_visits_bulk_add'),
    path('planned-visits/export/', views.planned_visits_export, name='planned_visits_export'),
    path('planned-visits/item/<int:pk>/delete/', views.planned_visit_item_delete, name='planned_visit_item_delete'),
    path('planned-visits/item/<int:pk>/execute/', views.planned_visit_item_execute, name='planned_visit_item_execute'),
    path('planned-visits/plan/<int:pk>/action/<str:action>/', views.plan_action, name='plan_action'),
    path('plans/<int:pk>/action/<str:action>/', views.plan_action, name='plan_action_alias'),
    path('planned-visits/plan/<int:pk>/request-edit/', views.plan_request_edit, name='plan_request_edit'),
    path('planned-visits/plan/<int:pk>/review-edit/', views.plan_review_edit_request, name='plan_review_edit_request'),
    path('planned-visits/plan/<int:pk>/edit/', views.plan_edit_page, name='plan_edit_page'),
    path('planned-visits/plan/<int:pk>/edit/api/search-areas/', views.plan_edit_search_areas_api, name='plan_edit_search_areas_api'),
    path('planned-visits/plan/<int:pk>/edit/api/search-bricks/', views.plan_edit_search_bricks_api, name='plan_edit_search_bricks_api'),
    path('planned-visits/plan/<int:pk>/copy/', views.plan_copy_page, name='plan_copy_page'),
    path('planned-visits/plan/<int:pk>/copy/api/search-areas/', views.plan_copy_search_areas_api, name='plan_copy_search_areas_api'),
    path('planned-visits/plan/<int:pk>/copy/api/search-bricks/', views.plan_copy_search_bricks_api, name='plan_copy_search_bricks_api'),
    path('planned-visits/plan/<int:pk>/delete/', views.plan_delete, name='plan_delete'),
    path('planned-visits/plan/<int:pk>/finish-editing/', views.plan_finish_editing, name='plan_finish_editing'),
    path('planned-visits/plan/<int:pk>/cancel-editing/', views.plan_cancel_editing, name='plan_cancel_editing'),

    # Visits
    path('visits/', views.visits_list, name='visits_list'),
    path('visits/create/', views.visit_create, name='visit_create'),
    path('visits/api/check-duplicate/', views.visit_check_duplicate_api, name='visit_check_duplicate_api'),
    path('visits/api/previous-visit/', views.visit_previous_info_api, name='visit_previous_info_api'),
    path('visits/export/', views.visits_export, name='visits_export'),
    path('visits/<int:pk>/', views.visit_detail, name='visit_detail'),
    path('visits/<int:pk>/edit/', views.visit_edit, name='visit_edit'),
    path('visits/<int:pk>/delete/', views.visit_delete, name='visit_delete'),
    path('visits/<int:pk>/answers/edit/', views.visit_update_answers, name='visit_update_answers'),
    path('visits/<int:pk>/action/<str:action>/', views.visit_action, name='visit_action'),

    # APIs
    path('api/templates/', views.visit_templates_api, name='visit_templates_api'),

    # Settings -> Visit Templates (Reference ERP URL Parity)
    path('settings/visits/templates/', views.visit_templates_list, name='visit_templates_list'),
    path('settings/visits/templates/export/', views.visit_templates_export, name='visit_templates_export'),
    path('settings/visits/templates/create/', views.visit_template_create, name='visit_template_create'),
    path('settings/visits/templates/<int:pk>/edit/', views.visit_template_edit, name='visit_template_edit'),
    path('settings/visits/templates/<int:pk>/preview/', views.visit_template_preview, name='visit_template_preview'),
    path('settings/visits/templates/<int:pk>/delete/', views.visit_template_delete, name='visit_template_delete'),
    path('settings/visits/templates/<int:pk>/toggle-status/', views.visit_template_toggle_status, name='visit_template_toggle_status'),

    # Question Builder endpoints
    path('settings/visits/templates/api/products-search/', views.visit_template_products_search_api, name='visit_template_products_search_api'),
    path('settings/visits/templates/<int:template_pk>/questions/add/', views.template_question_add, name='template_question_add'),
    path('settings/visits/templates/questions/<int:question_pk>/edit/', views.template_question_edit, name='template_question_edit'),
    path('settings/visits/templates/questions/<int:question_pk>/delete/', views.template_question_delete, name='template_question_delete'),
    path('settings/visits/templates/<int:template_pk>/questions/reorder/', views.template_questions_reorder, name='template_questions_reorder'),
]


