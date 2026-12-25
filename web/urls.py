from django.urls import path

from web import invites, shopping, stock, views, webhooks

urlpatterns = [
    path("", views.home, name="home"),
    path("home/", views.create_home, name="create-home"),
    path("add/", stock.add, name="add"),
    path("stock/<int:item_id>/", stock.edit, name="edit-stock"),
    path("shopping/", shopping.index, name="shopping"),
    path("shopping/finish/", shopping.finish, name="finish-shopping"),
    path("shopping/done/close/", shopping.close_done, name="close-done"),
    path("shopping/<int:item_id>/", shopping.edit, name="edit-shopping"),
    path("shopping/<int:item_id>/check/", shopping.check, name="check-shopping"),
    path("undo/<int:batch_id>/", views.undo, name="undo"),
    path("invite/", invites.invite, name="invite"),
    path("invite/accept/", invites.accept, name="invite-accept"),
    path("webhooks/auth/", webhooks.auth, name="auth-webhook"),
    path("logout/", views.logout, name="logout"),
    path("assets/<path:path>", views.static, name="static"),
]
