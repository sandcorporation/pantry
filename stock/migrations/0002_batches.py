import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

# 이미 있는 줄: 들어온 양은 지금 양, 산 날은 적은 날(한국 날짜).
BACKFILL = """
UPDATE stock_stockitem
SET arrived_amount = amount,
    arrived_count = count,
    arrived_unit = unit,
    bought_on = (added_at AT TIME ZONE 'Asia/Seoul')::date
"""

AMOUNTS = [
    ("count", "개수"),
    ("plenty", "넉넉함"),
    ("little", "조금"),
    ("none", "없음"),
    ("unknown", "양 안 적음"),
]


class Migration(migrations.Migration):
    dependencies = [
        ("kit_core", "0006_slot_binding"),
        ("stock", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="stockitem",
            name="arrived_amount",
            field=models.CharField(choices=AMOUNTS, default="unknown", max_length=7),
        ),
        migrations.AddField(
            model_name="stockitem",
            name="arrived_count",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=7, null=True),
        ),
        migrations.AddField(
            model_name="stockitem",
            name="arrived_unit",
            field=models.CharField(blank=True, default="", max_length=10),
        ),
        migrations.AddField(
            model_name="stockitem",
            name="version",
            field=models.PositiveIntegerField(default=1),
        ),
        migrations.AddField(
            model_name="stockitem",
            name="bought_on",
            field=models.DateField(null=True),
        ),
        migrations.RunSQL(BACKFILL, migrations.RunSQL.noop),
        migrations.AlterField(
            model_name="stockitem",
            name="bought_on",
            field=models.DateField(),
        ),
        migrations.CreateModel(
            name="Batch",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("created_at", models.DateTimeField()),
                ("via", models.CharField(max_length=9)),
                ("request_key", models.CharField(blank=True, default="", max_length=100)),
                ("request_digest", models.CharField(blank=True, default="", max_length=64)),
                (
                    "actor",
                    models.ForeignKey(
                        null=True,
                        on_delete=django.db.models.deletion.SET_NULL,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="kit_core.tenant",
                    ),
                ),
                (
                    "undoes",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="undos",
                        to="stock.batch",
                    ),
                ),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(
                        condition=models.Q(("request_key", ""), _negated=True),
                        fields=("tenant", "actor", "request_key"),
                        name="stock_batch_request_key_once",
                    )
                ],
            },
        ),
        migrations.CreateModel(
            name="Change",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("target", models.CharField(max_length=16)),
                ("target_id", models.CharField(max_length=26)),
                ("before", models.JSONField(null=True)),
                ("after", models.JSONField(null=True)),
                (
                    "batch",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="changes",
                        to="stock.batch",
                    ),
                ),
                (
                    "tenant",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to="kit_core.tenant",
                    ),
                ),
            ],
            options={
                "indexes": [
                    models.Index(
                        fields=["tenant", "target", "target_id"], name="stock_change_by_row"
                    )
                ],
                "constraints": [
                    models.UniqueConstraint(
                        fields=("batch", "target", "target_id"), name="stock_change_row_once"
                    )
                ],
            },
        ),
    ]
