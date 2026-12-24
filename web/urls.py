from django.urls import path

from web import invites, views

urlpatterns = [
    path("", views.home, name="home"),
    path("home/", views.create_home, name="create-home"),
    path("add/", views.add, name="add"),
    path("invite/", invites.invite, name="invite"),
    path("invite/accept/", invites.accept, name="invite-accept"),
    path("logout/", views.logout, name="logout"),
    path("assets/<path:path>", views.static, name="static"),
]
