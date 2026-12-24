"""화면 입력의 꼴만 본다. 재고의 규칙은 `stock.services` 가 본다."""

from typing import Any

from django import forms

from stock.services import MAX_NAME, MAX_UNIT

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


class AddForm(forms.Form):
    name = forms.CharField(required=False, max_length=MAX_NAME)
    amt = forms.CharField()
    count = forms.DecimalField(required=False, error_messages={"invalid": COUNT_MISSING})
    unit = forms.CharField(required=False, max_length=MAX_UNIT)
    place = forms.CharField(required=False)
    due = forms.ChoiceField(required=False, choices=[("", ""), ("print", ""), ("est", "")])
    date = forms.DateField(required=False, error_messages={"invalid": DATE_MISSING})

    def clean(self) -> dict[str, Any]:
        data = super().clean() or {}
        if data.get("due") and not data.get("date") and "date" not in self.errors:
            self.add_error("date", DATE_MISSING)
        return data
