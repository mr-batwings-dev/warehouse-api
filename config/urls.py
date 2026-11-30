from django.urls import path

from warehouse import views

urlpatterns = [
    path("health/", views.health),
    path("api/auth/login/", views.login),
    path("api/auth/logout/", views.logout),
    path("api/auth/me/", views.me),
    path("api/warehouse/", views.warehouse),
    path("api/pallets/", views.load),
    path("api/pallets/search/", views.pallet_search),
    path("api/pallets/<int:pk>/unload/", views.unload),
    path("api/shuttle/", views.shuttle),
    path("api/dashboard/", views.dashboard),
    path("api/users/", views.users),
    path("api/users/<int:pk>/", views.user_detail),
    path("api/users/<int:pk>/password/", views.user_password),
]
