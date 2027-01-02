from django.urls import path
from . import views

urlpatterns = [
    path('', views.products_list, name='products_list'),
    path('api/search/', views.catalog_products_search_api, name='catalog_products_search_api'),
    path('create/', views.product_create, name='product_create'),
    path('export/', views.products_export, name='products_export'),
    path('import/', views.product_import, name='product_import'),
    path('import/template/', views.product_import_template, name='product_import_template'),
    path('categories/', views.categories_list, name='categories_list'),
    path('categories/export/', views.categories_export, name='categories_export'),
    path('categories/<int:pk>/edit/', views.category_edit, name='category_edit'),
    path('categories/<int:pk>/delete/', views.category_delete, name='category_delete'),
    path('<int:pk>/', views.product_detail, name='product_detail'),
    path('<int:pk>/edit/', views.product_edit, name='product_edit'),
    path('<int:pk>/delete/', views.product_delete, name='product_delete'),
]

