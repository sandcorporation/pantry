from django.urls import path

from web import views

urlpatterns = [
    path("", views.home, name="home"),
    path("home/", views.create_home, name="create-home"),
    path("add/", views.add, name="add"),
    path("logout/", views.logout, name="logout"),
    path("assets/<path:path>", views.static, name="static"),
]
