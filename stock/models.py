from typing import Any

from django.conf import settings
from django.db import models
from django.db.models import Q
from sandcorp_kit.core.models import Tenant, TenantScoped

from stock.kcal import PerServing, per_serving


class Amount(models.TextChoices):
    COUNT = "count", "개수"
    PLENTY = "plenty", "넉넉함"
    LITTLE = "little", "조금"
    NONE = "none", "없음"
    UNKNOWN = "unknown", "양 안 적음"


def amount_text(amount: str, count: object, unit: str) -> str:
    if count is None:
        return str(Amount(amount).label)
    return f"{count.normalize():f}{unit}"  # type: ignore[attr-defined]


class StockItem(TenantScoped):
    """집에 있는 식재료 한 줄. 같은 이름도 산 날이 다르면 다른 줄이다.

    개수가 0 인 줄은 다 쓴 것이다 — 목록에는 없지만 행은 남는다."""

    class Place(models.TextChoices):
        FRIDGE = "냉장"
        FREEZER = "냉동"
        ROOM = "실온"
        UNSET = "", "안 정함"

    Amount = Amount

    name = models.CharField(max_length=50)
    place = models.CharField(max_length=2, choices=Place.choices, blank=True, default="")
    # 남은 양.
    amount = models.CharField(max_length=7, choices=Amount.choices, default=Amount.UNKNOWN)
    count = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    unit = models.CharField(max_length=10, blank=True, default="")
    # 처음 들어온 양.
    arrived_amount = models.CharField(max_length=7, choices=Amount.choices, default=Amount.UNKNOWN)
    arrived_count = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    arrived_unit = models.CharField(max_length=10, blank=True, default="")
    bought_on = models.DateField()
    expires_on = models.DateField(null=True, blank=True)
    # 포장에 적힌 날짜가 아니라 어림한 것.
    expires_estimated = models.BooleanField(default=False)
    added_at = models.DateTimeField()
    # 「쓰기」가 닿은 적이 있다. 상태를 그대로 두고 쓴 것(넉넉함 → 넉넉함)도 남는다.
    used = models.BooleanField(default=False)
    # 묶음이 이 줄을 바꿀 때마다 오른다. 옛 값으로 고치기를 막는다.
    version = models.PositiveIntegerField(default=1)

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
        return amount_text(self.amount, self.count, self.unit)


class ShoppingItem(TenantScoped):
    """장보기 목록의 한 줄. 한 집에 같은 이름은 하나다."""

    name = models.CharField(max_length=50)
    # 아니면 「장보기 끝」에 재고로 가지 않고 목록에서만 빠진다.
    food = models.BooleanField(default=True)
    # 살 양. 「없음」은 쓰지 않는다.
    amount = models.CharField(max_length=7, choices=Amount.choices, default=Amount.UNKNOWN)
    count = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    unit = models.CharField(max_length=10, blank=True, default="")
    # 재고에 넣을 장소와 예상 보관 일수.
    place = models.CharField(max_length=2, choices=StockItem.Place.choices, blank=True, default="")
    keep_days = models.PositiveIntegerField(null=True, blank=True)
    # 묶음이 아니라 `services.check_shopping` 이 바꾼다. 버전도 오르지 않는다.
    checked = models.BooleanField(default=False)
    version = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [  # noqa: RUF012
            # 커밋 때 본다 — 되돌리기가 이름을 맞바꾸는 도중에는 잠깐 겹친다.
            models.UniqueConstraint(
                fields=["tenant", "name"],
                name="stock_shopping_name_once",
                deferrable=models.Deferrable.DEFERRED,
            ),
            models.CheckConstraint(
                condition=Q(amount="count", count__isnull=False)
                | (~Q(amount="count") & Q(count__isnull=True)),
                name="stock_shopping_count_only_for_count",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class Batch(TenantScoped):
    """묶음: 한 번에 저장된 변경 전체. 되돌리기의 단위이고 되돌리기도 묶음이다."""

    created_at = models.DateTimeField()
    # 탈퇴한 사람의 묶음은 남는다.
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, related_name="+"
    )
    via = models.CharField(max_length=9)
    undoes = models.ForeignKey(
        "self", on_delete=models.CASCADE, null=True, blank=True, related_name="undos"
    )
    request_key = models.CharField(max_length=100, blank=True, default="")
    request_digest = models.CharField(max_length=64, blank=True, default="")

    class Meta:
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(
                fields=["tenant", "actor", "request_key"],
                condition=~Q(request_key=""),
                name="stock_batch_request_key_once",
            )
        ]

    def __str__(self) -> str:
        return f"묶음 {self.pk}"


class Change(TenantScoped):
    """묶음 안의 줄 하나: 대상과 전·후 값. 전이 없으면 만든 것, 후가 없으면 지운 것이다."""

    batch = models.ForeignKey(Batch, on_delete=models.CASCADE, related_name="changes")
    target = models.CharField(max_length=16)
    target_id = models.CharField(max_length=26)
    before = models.JSONField(null=True)
    after = models.JSONField(null=True)

    class Meta:
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(
                fields=["batch", "target", "target_id"], name="stock_change_row_once"
            )
        ]
        indexes = [  # noqa: RUF012
            models.Index(fields=["tenant", "target", "target_id"], name="stock_change_by_row")
        ]

    def __str__(self) -> str:
        return f"{self.batch_id}:{self.target}:{self.target_id}"


class CookLog(TenantScoped):
    """해 먹은 기록. 쓴 재료는 같은 묶음의 재고 변경에 남는다."""

    # 한국 날짜.
    cooked_on = models.DateField()
    menu = models.CharField(max_length=50)
    note = models.CharField(max_length=200, blank=True, default="")
    version = models.PositiveIntegerField(default=1)

    def __str__(self) -> str:
        return f"{self.cooked_on} {self.menu}"


class Recipe(TenantScoped):
    name = models.CharField(max_length=50)
    servings = models.PositiveSmallIntegerField()
    # 차례가 있는 목록. 재료는 {"name", "amount", "kcal"}(`kcal` 은 비면 적지 않는다), 순서는
    # 글이거나 칸 객체(`stock/steps.py`). DB 에는 안 쓰는 `kcal_per_serving` 열이 남아 있다.
    ingredients = models.JSONField(default=list, blank=True)
    steps = models.JSONField(default=list, blank=True)
    version = models.PositiveIntegerField(default=1)

    def __str__(self) -> str:
        return self.name

    @property
    def kcal(self) -> PerServing:
        """1인분 열량. 저장하지 않고 재료에서 계산한다."""
        return per_serving(self.ingredients, self.servings)


class Meal(TenantScoped):
    """식단의 한 줄(요리 하나). 레시피에서 가져와도 복사본이라 서로 따로 바뀐다."""

    class Slot(models.TextChoices):
        BREAKFAST = "아침", "아침"
        LUNCH = "점심", "점심"
        DINNER = "저녁", "저녁"
        UNSET = "", "안 정함"

    class Status(models.TextChoices):
        LEFT = "left", "남음"
        DONE = "done", "완료"

    # 비면 「언제든」. 끼니는 날짜가 있을 때만.
    planned_on = models.DateField(null=True, blank=True)
    slot = models.CharField(max_length=2, choices=Slot.choices, blank=True, default="")
    name = models.CharField(max_length=50)
    servings = models.PositiveSmallIntegerField()
    # 레시피와 같은 꼴에 재료마다 `use`(쓸 재고)를 더한다. 재료와 순서의 넣는 것에는 직접 적은
    # 인분과 값이 지금과 다를 때 `typed` 가 붙는다(`stock/portion.py`).
    ingredients = models.JSONField(default=list, blank=True)
    steps = models.JSONField(default=list, blank=True)
    # 가져온 레시피의 번호와 그때의 버전. 외래 키가 아니다 — 레시피를 지워도 이 줄은 안 바뀐다.
    recipe_id = models.PositiveBigIntegerField(null=True, blank=True)
    recipe_version = models.PositiveIntegerField(null=True, blank=True)
    # 가져오거나 이 요리로 바꾼 때 본 레시피 내용의 지문.
    recipe_seen = models.JSONField(default=list, blank=True)
    status = models.CharField(max_length=4, choices=Status.choices, default=Status.LEFT)
    # 완료가 만든 해 먹은 기록의 번호. 외래 키가 아니다 — 기록의 저장 꼴은 그대로 둔다.
    cook_id = models.PositiveBigIntegerField(null=True, blank=True)
    # 완료할 때 모자라거나 줄이지 못한 재료(`stock/cuts.py` 의 `Lacked` 칸).
    lacked = models.JSONField(default=list, blank=True, db_default=[])
    version = models.PositiveIntegerField(default=1)

    class Meta:
        constraints = [  # noqa: RUF012
            models.CheckConstraint(
                condition=Q(planned_on__isnull=False) | Q(slot=""),
                name="stock_meal_slot_needs_date",
            )
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def kcal(self) -> PerServing:
        """1인분 열량."""
        return per_serving(self.ingredients, self.servings)


class MealCheck(TenantScoped):
    """담아 둔(체크한) 식단 줄. (재고 이름, 처음 필요했던 단위)마다 한 줄이다.

    식단 줄은 저장하지 않고 `stock.shortage` 가 셈한다. 묶음의 대상이 아니다."""

    name = models.CharField(max_length=50)
    # 상태로 적은 재료의 줄은 빈 글.
    need_unit = models.CharField(max_length=10, blank=True, default="")
    # 이 체크가 채운 필요. 산 단위를 바꿔도 그대로다. 상태의 줄은 비어 있다.
    need = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    # 실제로 산 값.
    amount = models.CharField(max_length=7, choices=Amount.choices)
    count = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    unit = models.CharField(max_length=10, blank=True, default="")
    # None 은 정하지 않음 — 같은 이름의 재고를 따른다. 빈 글은 「안 정함」을 고른 것이다.
    place = models.CharField(  # noqa: DJ001
        max_length=2, choices=StockItem.Place.choices, null=True, blank=True
    )
    keep_days = models.PositiveIntegerField(null=True, blank=True)
    # 담을 때 모자랐던 요리의 번호. 외래 키가 아니다 — 요리를 지워도 이 줄은 남는다.
    meal_ids = models.JSONField(default=list, blank=True)

    class Meta:
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(
                fields=["tenant", "name", "need_unit"], name="stock_mealcheck_once"
            ),
            models.CheckConstraint(
                condition=Q(amount="count", count__isnull=False)
                | (~Q(amount="count") & Q(count__isnull=True)),
                name="stock_mealcheck_count_only_for_count",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class HomeInfo(TenantScoped):
    """집마다 한 줄. 이름은 `Tenant.name` 에만 두고 여기서 읽고 쓴다."""

    people = models.PositiveSmallIntegerField()
    cannot_eat = models.JSONField(default=list, blank=True)
    dislikes = models.JSONField(default=list, blank=True)
    tools = models.JSONField(default=list, blank=True)
    # 사람별: `[{"nickname", "cannot_eat", "can_eat", "dislikes"}]`. `can_eat`(먹어도 되는 것)은
    # 비면 적지 않는다. 로그인한 구성원과 잇지 않는다. `cannot_eat`·`dislikes` 칸은 「모두」의
    # 것이다. DB 기본값은 이 칸을 모르는 이전 이미지가 행을 더해도 실패하지 않게 둔다.
    diners = models.JSONField(default=list, blank=True, db_default=[])
    version = models.PositiveIntegerField(default=1)

    _renamed = False

    class Meta:
        constraints = [  # noqa: RUF012
            models.UniqueConstraint(fields=["tenant"], name="stock_homeinfo_once")
        ]

    def __str__(self) -> str:
        return f"집 정보 {self.tenant_id}"

    @property
    def name(self) -> str:
        return str(self.tenant.name)

    @name.setter
    def name(self, value: str) -> None:
        self.tenant.name = value
        self._renamed = True

    def save(self, *args: Any, **kwargs: Any) -> None:
        super().save(*args, **kwargs)
        if self._renamed:
            Tenant.objects.filter(pk=self.tenant_id).update(name=self.name)
