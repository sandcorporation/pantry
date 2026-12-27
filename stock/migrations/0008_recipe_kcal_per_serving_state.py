from django.db import migrations


class Migration(migrations.Migration):
    """`Recipe.kcal_per_serving` 을 모델 상태에서만 뺀다.

    열은 DB 에 남아 이전 이미지가 읽고 쓴다. 나중에 열을 지울 때는 마이그레이션 하나면 된다.
    """

    dependencies = [
        ("stock", "0007_recipe_kcal_per_serving"),
    ]

    operations = [
        migrations.SeparateDatabaseAndState(
            state_operations=[
                migrations.RemoveField(model_name="recipe", name="kcal_per_serving"),
            ],
            database_operations=[],
        ),
    ]
