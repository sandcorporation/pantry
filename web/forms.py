"""화면 입력의 꼴만 본다. 재고의 규칙은 `stock.services` 가 본다."""

from typing import Any, cast
from uuid import uuid4

from django import forms
from django.http import QueryDict

from stock.batches import RequestUndone
from stock.models import Amount
from stock.services import MAX_NAME, MAX_REQUEST_KEY, MAX_UNIT

COUNT_MISSING = "개수를 적어 주세요."
DATE_MISSING = "날짜를 골라 주세요."


def split_list(text: str) -> list[str]:
    """쉼표로 나눈 목록 칸."""
    return [part.strip() for part in text.split(",") if part.strip()]


def key_after(error: Exception, key: str) -> str:
    """거절한 폼을 다시 그릴 때 실을 요청 키. 되돌린 요청이라 거절했으면 새 키를 준다 — 옛 키로는
    다시 눌러도 저장되지 않는다."""
    return uuid4().hex if isinstance(error, RequestUndone) else key


def renew_key(form: forms.Form, error: Exception) -> None:
    """`key_after` 를 Django 폼에."""
    data = cast(QueryDict, form.data).copy()  # 이 폼들은 `request.POST` 로 만든다
    data["request_key"] = key_after(error, data.get("request_key", ""))
    form.data = data


class HomeForm(forms.Form):
    name = forms.CharField(
        max_length=50,
        error_messages={"required": "집 이름을 적어 주세요.", "max_length": "50자까지입니다."},
    )
    people = forms.IntegerField(
        min_value=1,
        max_value=99,
        error_messages={
            "required": "1 이상 적어 주세요.",
            "invalid": "1 이상 적어 주세요.",
            "min_value": "1 이상 적어 주세요.",
            "max_value": "99 이하로 적어 주세요.",
        },
    )


class RecipeForm(forms.Form):
    """레시피 고치기. 재료 줄은 `web.ingredient_rows`, 순서 줄은 `web.step_rows`."""

    name = forms.CharField(required=False)
    servings = forms.IntegerField(
        error_messages={"required": "1 이상 적어 주세요.", "invalid": "1 이상 적어 주세요."}
    )
    version = forms.IntegerField(required=False)
    request_key = forms.CharField(required=False, max_length=MAX_REQUEST_KEY)

    @property
    def first_error(self) -> str:
        return next((name for name in self.fields if name in self.errors), "")


class HomeInfoForm(HomeForm):
    """집 정보 고치기. 목록은 쉼표로 나눈다. `version` 은 읽은 판."""

    cannot_eat = forms.CharField(required=False)
    dislikes = forms.CharField(required=False)
    tools = forms.CharField(required=False)
    version = forms.IntegerField(required=False)

    def items(self, name: str) -> list[str]:
        return split_list(self.cleaned_data[name])


class StockForm(forms.Form):
    """더하기와 고치기. `version` 은 읽은 줄의 판, `request_key` 는 두 번 누름을 막는다."""

    name = forms.CharField(required=False, max_length=MAX_NAME)
    amt = forms.CharField()
    count = forms.DecimalField(required=False, error_messages={"invalid": COUNT_MISSING})
    unit = forms.CharField(required=False, max_length=MAX_UNIT)
    place = forms.CharField(required=False)
    due = forms.ChoiceField(required=False, choices=[("", ""), ("print", ""), ("est", "")])
    date = forms.DateField(required=False, error_messages={"invalid": DATE_MISSING})
    version = forms.IntegerField(required=False)
    request_key = forms.CharField(required=False, max_length=MAX_REQUEST_KEY)

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if data.get("due") and not data.get("date") and "date" not in self.errors:
            self.add_error("date", DATE_MISSING)
        return data

    @property
    def first_error(self) -> str:
        """초점을 줄 칸."""
        return next((name for name in self.fields if name in self.errors), "")


class BoughtForm(forms.Form):
    """담은 식단 줄의 실제로 산 값."""

    amt = forms.CharField()
    count = forms.DecimalField(required=False, error_messages={"invalid": COUNT_MISSING})
    unit = forms.CharField(required=False, max_length=MAX_UNIT)
    place = forms.CharField(required=False)
    keep_days = forms.IntegerField(
        required=False, error_messages={"invalid": "1 이상 적어 주세요."}
    )

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        # 「넉넉함」이면 보이지 않는 개수 칸은 보지 않는다.
        if data.get("amt") == Amount.PLENTY:
            self.errors.pop("count", None)
        return data

    @property
    def first_error(self) -> str:
        """초점을 줄 칸."""
        return next((name for name in self.fields if name in self.errors), "")


class ShoppingForm(forms.Form):
    """장보기 줄 고치기. `non` 은 「식재료 아님」."""

    name = forms.CharField(required=False, max_length=MAX_NAME)
    non = forms.BooleanField(required=False)
    amt = forms.CharField()
    count = forms.DecimalField(required=False, error_messages={"invalid": COUNT_MISSING})
    unit = forms.CharField(required=False, max_length=MAX_UNIT)
    place = forms.CharField(required=False)
    # `keep` 은 겹친 고침 서랍의 단추 이름이다.
    keep_days = forms.IntegerField(
        required=False, error_messages={"invalid": "1 이상 적어 주세요."}
    )
    version = forms.IntegerField(required=False)
    request_key = forms.CharField(required=False, max_length=MAX_REQUEST_KEY)

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        # 식재료가 아니면 보이지 않는 칸은 보지 않는다.
        if data.get("non"):
            self.errors.pop("keep_days", None)
            data["keep_days"] = None
        return data

    @property
    def first_error(self) -> str:
        """초점을 줄 칸."""
        return next((name for name in self.fields if name in self.errors), "")
