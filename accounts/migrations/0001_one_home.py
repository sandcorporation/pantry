from django.db import migrations


class Migration(migrations.Migration):
    """한 사람의 활성 멤버십은 하나 — 집 만들기와 (뒤의) 초대 받기가 같은 제약을 쓴다."""

    initial = True
    dependencies = [("kit_core", "0006_slot_binding")]

    operations = [
        migrations.RunSQL(
            sql=(
                "CREATE UNIQUE INDEX accounts_one_home ON kit_core_membership (user_id)"
                " WHERE status = 'active'"
            ),
            reverse_sql="DROP INDEX accounts_one_home",
        )
    ]
