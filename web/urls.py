from django.urls import path

from web import done, house, how, invites, log, meals, recipes, shopping, stock, views, webhooks

urlpatterns = [
    path("", views.home, name="home"),
    path("home/", views.create_home, name="create-home"),
    path("add/", stock.add, name="add"),
    path("stock/<int:item_id>/", stock.edit, name="edit-stock"),
    path("meals/", meals.index, name="meals"),
    path("meals/<int:meal_id>/", meals.detail, name="meal"),
    path("meals/<int:meal_id>/delete/", meals.delete, name="delete-meal"),
    path("meals/<int:meal_id>/anytime/", meals.anytime, name="meal-anytime"),
    path("meals/<int:meal_id>/save-recipe/", meals.save_recipe, name="save-meal-recipe"),
    path("meals/<int:meal_id>/done/", done.done, name="meal-done"),
    path("shopping/", shopping.index, name="shopping"),
    path("shopping/finish/", shopping.finish, name="finish-shopping"),
    path("shopping/done/close/", shopping.close_done, name="close-done"),
    path("shopping/<int:item_id>/", shopping.edit, name="edit-shopping"),
    path("shopping/<int:item_id>/check/", shopping.check, name="check-shopping"),
    # 식단 줄은 이름과 단위를 주소에 싣지 않는다.
    path("shopping/meals/check/", shopping.check_meal, name="check-meal-line"),
    path("shopping/meals/<int:check_id>/", shopping.edit_meal, name="edit-meal-check"),
    path("recipes/", recipes.index, name="recipes"),
    path("recipes/<int:recipe_id>/", recipes.detail, name="recipe"),
    path("recipes/<int:recipe_id>/edit/", recipes.edit, name="edit-recipe"),
    # 재료 줄에 칼로리가 있는 폼은 여기로 보낸다. 이전 이미지에는 없는 주소라 그쪽이 저장하지
    # 않는다(저장하면 재료의 칼로리를 지운다).
    path("recipes/<int:recipe_id>/save-lines/", recipes.edit, name="save-recipe"),
    # 배포 전에 연 화면이 보내는 주소.
    path("recipes/<int:recipe_id>/save/", recipes.edit, name="save-recipe-before"),
    path("recipes/<int:recipe_id>/delete/", recipes.delete, name="delete-recipe"),
    path("log/", log.cooked, name="log"),
    path("log/changes/", log.changes, name="log-changes"),
    path("log/<int:cook_id>/", how.made, name="made"),
    path("log/<int:cook_id>/save-recipe/", how.save_recipe, name="save-made-recipe"),
    path("house/", house.show, name="house"),
    path("house/edit/", house.edit, name="edit-home"),
    path("house/diners/new/", house.add_diner, name="add-diner"),
    path("house/diners/<int:number>/", house.edit_diner, name="edit-diner"),
    path("house/invites/", house.make_invite, name="make-invite"),
    path("house/invites/<int:invite_id>/cancel/", house.cancel_invite, name="cancel-invite"),
    path("house/members/<int:membership_id>/remove/", house.remove, name="remove-member"),
    path("house/members/<int:membership_id>/access/", house.set_access, name="set-access"),
    path("house/leave/", house.leave, name="leave-home"),
    path("house/delete/", house.delete, name="delete-home"),
    path("undo/<int:batch_id>/", views.undo, name="undo"),
    path("invite/", invites.invite, name="invite"),
    path("invite/accept/", invites.accept, name="invite-accept"),
    path("webhooks/auth/", webhooks.auth, name="auth-webhook"),
    path("logout/", views.logout, name="logout"),
    path("assets/<path:path>", views.static, name="static"),
]
