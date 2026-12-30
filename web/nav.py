"""이동 단추. 화면이 생기면 `ITEMS` 에 한 줄 더한다(아이콘은 `web/_icon.html` 에 이미 있다).

`key` 는 `stock`·`meals`·`shopping`·`recipes`·`log`·`house` 이고,
화면은 그 값을 `current` 로 넘긴다."""

from dataclasses import dataclass

from django.http import HttpRequest


@dataclass(frozen=True)
class Item:
    key: str
    label: str
    url_name: str


ITEMS = (
    Item("stock", "재고", "home"),
    Item("meals", "식단", "meals"),
    Item("shopping", "장보기", "shopping"),
    Item("recipes", "레시피", "recipes"),
    Item("log", "기록", "log"),
    Item("house", "집", "house"),
)


def context(request: HttpRequest) -> dict[str, object]:
    return {"nav_items": ITEMS}
