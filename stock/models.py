from django.db import models
from django.db.models import Q
from sandcorp_kit.core.models import TenantScoped


class StockItem(TenantScoped):
    """집에 있는 식재료 한 줄. 같은 이름도 산 날이 다르면 다른 줄이다."""

    class Place(models.TextChoices):
        FRIDGE = "냉장"
        FREEZER = "냉동"
        ROOM = "실온"
        UNSET = "", "안 정함"

    class Amount(models.TextChoices):
        COUNT = "count", "개수"
        PLENTY = "plenty", "넉넉함"
        LITTLE = "little", "조금"
        NONE = "none", "없음"
        UNKNOWN = "unknown", "양 안 적음"

    name = models.CharField(max_length=50)
    place = models.CharField(max_length=2, choices=Place.choices, blank=True, default="")
    amount = models.CharField(max_length=7, choices=Amount.choices, default=Amount.UNKNOWN)
    count = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    unit = models.CharField(max_length=10, blank=True, default="")
    expires_on = models.DateField(null=True, blank=True)
    # 포장에 적힌 날짜가 아니라 어림한 것.
    expires_estimated = models.BooleanField(default=False)
    added_at = models.DateTimeField()

    class Meta:
        constraints = [  # noqa: RUF012
            models.CheckConstraint(
                condition=Q(amount="count", count__isnull=False)
                | (~Q(amount="count") & Q(count__isnull=True)),
                name="stock_count_only_for_count",
            )
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def amount_text(self) -> str:
        if self.count is None:
            return str(self.get_amount_display())
        return f"{self.count.normalize():f}{self.unit}"
