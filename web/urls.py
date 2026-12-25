from django.urls import path

from web import house, invites, log, recipes, shopping, stock, views, webhooks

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
    path("recipes/", recipes.index, name="recipes"),
    path("recipes/<int:recipe_id>/", recipes.detail, name="recipe"),
    path("recipes/<int:recipe_id>/edit/", recipes.edit, name="edit-recipe"),
    path("recipes/<int:recipe_id>/delete/", recipes.delete, name="delete-recipe"),
    path("log/", log.cooked, name="log"),
    path("log/changes/", log.changes, name="log-changes"),
    path("house/", house.show, name="house"),
    path("house/edit/", house.edit, name="edit-home"),
    path("house/invites/", house.make_invite, name="make-invite"),
    path("house/invites/<int:invite_id>/cancel/", house.cancel_invite, name="cancel-invite"),
    path("house/members/<int:membership_id>/remove/", house.remove, name="remove-member"),
    path("house/leave/", house.leave, name="leave-home"),
    path("house/delete/", house.delete, name="delete-home"),
    path("undo/<int:batch_id>/", views.undo, name="undo"),
    path("invite/", invites.invite, name="invite"),
    path("invite/accept/", invites.accept, name="invite-accept"),
    path("webhooks/auth/", webhooks.auth, name="auth-webhook"),
    path("logout/", views.logout, name="logout"),
    path("assets/<path:path>", views.static, name="static"),
]
