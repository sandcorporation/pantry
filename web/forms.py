"""화면 입력의 꼴만 본다. 재고의 규칙은 `stock.services` 가 본다."""

from typing import Any

from django import forms

from stock.services import MAX_NAME, MAX_REQUEST_KEY, MAX_UNIT

COUNT_MISSING = "개수를 적어 주세요."
DATE_MISSING = "날짜를 골라 주세요."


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
