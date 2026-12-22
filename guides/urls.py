from django.urls import path
from . import seller_views, views

urlpatterns = [
    path('', views.home, name='home'),
    path('dashboard/', views.dashboard, name='dashboard'),
    path('login/', views.user_login, name='login'),
    path('logout/', views.user_logout, name='logout'),
    path('sin-acceso/', views.no_access, name='no_access'),
    path('vendedor/ingresar/', seller_views.seller_login, name='seller_login'),
    path('vendedor/codigo/', seller_views.seller_verify, name='seller_verify'),
    path('vendedor/mis-guias/', seller_views.seller_guides, name='seller_guides'),
    path('vendedor/guias/<int:guide_id>/', seller_views.seller_guide_detail, name='seller_guide_detail'),
    path('clientes/buscar/', views.search_client_by_rut, name='search_client'),
    path('guias/', views.guide_list, name='guide_list'),
    path('guias/cerradas/', views.closed_guides, name='closed_guides'),
    path('guias/nueva/', views.create_guide, name='create_guide'),
    path('guias/<int:guide_id>/', views.guide_detail, name='guide_detail'),
    path('guias/exportar-planificacion/', views.export_route_planning, name='export_route_planning'),
    path('transportista/mis-guias/', views.transportista_guides, name='transportista_guides'),
    path('inicio/', views.hub, name='hub'),
    path('reportes/transportistas/', views.transportista_report, name='transportista_report'),
    path('clientes/importar/', views.import_clients, name='import_clients'),
    path('guias/importar-excel/', views.import_guides_excel, name='import_guides_excel'),
    path('guias/asignar/', views.bulk_assign_guides, name='bulk_assign_guides'),
    path('guias/<int:guide_id>/editar-direccion/', views.update_guide_address, name='update_guide_address'),
    path('guias/<int:guide_id>/eliminar/', views.confirm_delete_guide, name='confirm_delete_guide'),
    path('guias/<int:guide_id>/eliminar/confirmar/', views.delete_guide, name='delete_guide'),
]