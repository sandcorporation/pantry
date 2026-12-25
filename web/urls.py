from django.urls import path

from web import invites, stock, views, webhooks

urlpatterns = [
    path("", views.home, name="home"),
    path("home/", views.create_home, name="create-home"),
    path("add/", stock.add, name="add"),
    path("stock/<int:item_id>/", stock.edit, name="edit-stock"),
    path("undo/<int:batch_id>/", views.undo, name="undo"),
    path("invite/", invites.invite, name="invite"),
    path("invite/accept/", invites.accept, name="invite-accept"),
    path("webhooks/auth/", webhooks.auth, name="auth-webhook"),
    path("logout/", views.logout, name="logout"),
    path("assets/<path:path>", views.static, name="static"),
]
