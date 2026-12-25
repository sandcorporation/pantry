"""레시피 화면과 기록 화면. 규칙 자체는 `stock/tests` 가 본다."""

import re
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import DatabaseError
from django.test import Client

from config.tests.support import Idp, at_home, call, join, result
from stock import records, services
from stock.batches import Saved
from stock.models import Amount, Recipe
from web.tests.test_stock_pages import page, signed_in, undo_url

pytestmark = pytest.mark.django_db

LOG = "/log/changes/"


def save(user: User, *changes: services.AnyChange) -> Saved:
    with at_home(user) as principal:
        return services.apply_changes(principal, list(changes))


def stew(user: User) -> int:
    saved = save(
        user,
        records.AddRecipe(
            "김치찌개",
            2,
            [records.Ingredient("배추김치", "1/4포기"), records.Ingredient("두부", "1모")],
            ["볶는다.", "끓인다."],
        ),
    )
    return int(saved.changes[0].id)


def recipe(user: User, recipe_id: int) -> Recipe | None:
    with at_home(user):
        return Recipe.objects.filter(pk=recipe_id).first()


def edit_form(**values: Any) -> dict[str, Any]:
    form = {
        "name": "김치찌개",
        "servings": "3",
        "ingredient_name": ["배추김치", "", "대파"],
        "ingredient_amount": ["1/4포기", "", ""],
        "steps": "볶는다.\n\n더 끓인다.",
        "version": "1",
        "request_key": "",
    }
    return form | values


def batch_html(html: str, number: int | None) -> str:
    return html.split(f'id="batch-{number}"')[1].split('id="batch-')[0]


def test_empty_screens_follow_the_spec() -> None:
    web, _ = signed_in()

    assert "저장한 레시피가 없습니다" in page(web.get("/recipes/"))
    assert "기록이 없습니다" in page(web.get("/log/"))
    changes = page(web.get(LOG))
    assert "기록이 없습니다" in changes
    for url in ('href="/recipes/"', 'href="/log/"'):
        assert url in changes


def test_a_recipe_is_listed_read_edited_and_the_edit_undone() -> None:
    web, user = signed_in()
    number = stew(user)

    assert f'href="/recipes/{number}/"' in page(web.get("/recipes/"))
    shown = page(web.get(f"/recipes/{number}/"))
    assert "2인분" in shown and "1/4포기" in shown and "끓인다." in shown
    drawer = page(web.get(f"/recipes/{number}/edit/"))
    assert 'value="배추김치"' in drawer
    assert "\n볶는다.</textarea>" in drawer and "\n끓인다.</textarea>" in drawer

    after = web.post(f"/recipes/{number}/edit/", edit_form(), follow=True)

    assert "김치찌개 레시피를 고쳤습니다." in page(after)
    held = recipe(user, number)
    assert held is not None and held.servings == 3
    assert [line["name"] for line in held.ingredients] == ["배추김치", "대파"]
    assert held.steps == ["볶는다.", "더 끓인다."]
    web.post(undo_url(page(after)), {"next": f"/recipes/{number}/"})
    undone = recipe(user, number)
    assert undone is not None and undone.servings == 2


def test_wrong_values_stay_in_the_recipe_drawer() -> None:
    web, user = signed_in()
    number = stew(user)

    response = web.post(
        f"/recipes/{number}/edit/",
        edit_form(name="", servings="0", ingredient_name=[""], ingredient_amount=["1모"]),
    )

    assert response.status_code == 400
    html = page(response)
    assert "이름을 적어 주세요." in html
    assert "1 이상 적어 주세요." in html
    assert "재료 이름을 적거나 그 줄을 빼 주세요." in html
    held = recipe(user, number)
    assert held is not None and held.version == 1


def test_rows_are_added_and_removed_without_script() -> None:
    web, user = signed_in()
    number = stew(user)
    url = f"/recipes/{number}/edit/"

    added = page(web.post(url, edit_form(add_row="1")))
    removed = page(web.post(url, edit_form(del_row="1")))

    assert added.count('name="ingredient_name"') == 5  # 보낸 셋, 새 줄, 틀
    assert removed.count('name="ingredient_name"') == 3
    assert 'value="배추김치"' not in removed
    held = recipe(user, number)
    assert held is not None and held.version == 1


def test_a_clashing_recipe_edit_shows_both_and_keeps_either() -> None:
    web, user = signed_in()
    number = stew(user)
    save(user, records.UpdateRecipe(str(number), 1, servings=4))
    url = f"/recipes/{number}/edit/"

    clash = web.post(url, edit_form())

    assert clash.status_code == 409
    html = page(clash)
    assert "다른 사람이 먼저 고쳤습니다" in html
    assert "가족: 4인분" in html and "내 값: 3인분" in html
    assert 'name="version" value="2"' in html
    assert html.count('name="ingredient_name"') == 3

    theirs = web.post(url, edit_form(keep="theirs"), follow=True)
    assert "가족이 고친 값을 그대로 뒀습니다." in page(theirs)
    web.post(url, edit_form(version="2", keep="mine"))
    held = recipe(user, number)
    assert held is not None and held.servings == 3


def test_a_failed_save_keeps_the_recipe_input(monkeypatch: pytest.MonkeyPatch) -> None:
    web, user = signed_in()
    number = stew(user)

    def fail(*args: object, **kwargs: object) -> None:
        raise DatabaseError

    monkeypatch.setattr(services, "apply_changes", fail)
    response = web.post(f"/recipes/{number}/edit/", edit_form(name="새 이름"))

    assert response.status_code == 503
    assert "저장하지 못했습니다. 다시 눌러 주세요." in page(response)
    assert 'value="새 이름"' in page(response)


def test_a_recipe_is_removed_and_brought_back() -> None:
    web, user = signed_in()
    number = stew(user)
    url = f"/recipes/{number}/delete/"

    stale = web.post(url, {"version": "9"}, follow=True)
    assert "다른 사람이 먼저 고쳤습니다." in page(stale)
    after = web.post(url, {"version": "1"}, follow=True)

    assert "김치찌개 레시피를 지웠습니다." in page(after)
    assert recipe(user, number) is None
    assert web.get(f"/recipes/{number}/").status_code == 404
    web.post(undo_url(page(after)), {"next": "/recipes/"})
    assert recipe(user, number) is not None


def test_another_homes_recipe_is_missing() -> None:
    _, user = signed_in()
    number = stew(user)
    other, _ = signed_in("sub-2", "옆집")

    for response in (
        other.get(f"/recipes/{number}/"),
        other.get(f"/recipes/{number}/edit/"),
        other.post(f"/recipes/{number}/edit/", edit_form()),
        other.post(f"/recipes/{number}/delete/", {"version": "1"}),
    ):
        assert response.status_code == 404
        assert "없는 레시피입니다" in page(response)
    assert recipe(user, number) is not None


def test_cooked_records_are_listed_newest_first() -> None:
    web, user = signed_in()
    save(user, records.AddCook("된장찌개", "조금 짰다"))
    save(user, records.AddCook("제육볶음"))

    html = page(web.get("/log/"))

    assert html.index("제육볶음") < html.index("된장찌개")
    assert "조금 짰다" in html and "오늘" in html
    assert 'href="/log/changes/"' in html


def test_changes_show_time_person_way_rows_and_undo(idp: Idp) -> None:
    web, user = signed_in()
    tofu = save(user, services.AddStock("두부", amount=Amount.COUNT, count=Decimal(2), unit="모"))
    by_ai = result(
        call(
            idp.token("sub-1"),
            "apply_changes",
            {"changes": [{"op": "add", "target": "stock", "name": "우유"}]},
        )
    )

    html = page(web.get(LOG))

    first = batch_html(html, tofu.batch)
    assert re.search(r"\d\d:\d\d · 나 · 웹", first)
    assert "<h3>두부 더함</h3>" in first
    assert "더함 · 2모 · 보관할 곳 안 정함 · 기한 안 정함" in first
    assert f'action="/undo/{tofu.batch}/"' in first
    assert "· 나 · AI" in batch_html(html, by_ai["batch"])

    after = web.post(f"/undo/{tofu.batch}/", {"next": LOG}, follow=True)
    assert "되돌렸습니다." in page(after)
    # 누른 묶음으로 돌아간다.
    assert after.redirect_chain == [(f"{LOG}#batch-{tofu.batch}", 302)]
    assert "되돌림</span>" in batch_html(page(after), tofu.batch)
    assert "<h3>되돌림: 두부 더함</h3>" in page(after)


def test_a_batch_of_several_rows_says_added_or_removed_only_when_all_were() -> None:
    web, user = signed_in()
    added = save(user, services.AddShopping("두부"), services.AddShopping("우유"))
    first, second = (row.id for row in added.changes)
    mixed = save(user, services.AddShopping("계란"), services.RemoveShopping(first, 1))
    removed = save(
        user,
        services.RemoveShopping(second, 1),
        services.RemoveShopping(mixed.changes[0].id, 1),
    )

    html = page(web.get(LOG))

    assert "<h3>두부 외 1개 더함</h3>" in batch_html(html, added.batch)
    assert "<h3>계란 외 1개 고침</h3>" in batch_html(html, mixed.batch)
    assert "<h3>우유 외 1개 뺌</h3>" in batch_html(html, removed.batch)


def test_edits_show_before_and_after() -> None:
    web, user = signed_in()
    tofu = save(user, services.AddStock("두부", amount=Amount.COUNT, count=Decimal(2), unit="모"))
    used = save(user, services.UseStock(name="두부", count=Decimal(1)))

    row = batch_html(page(web.get(LOG)), used.batch)

    assert "<h3>두부 고침</h3>" in row
    assert re.search(r"2모 <span.*에서</span> 1모", row)
    assert tofu.batch is not None


def test_a_blocked_batch_shows_why_and_what_to_undo_first() -> None:
    web, user = signed_in()
    tofu = save(user, services.AddStock("두부", amount=Amount.COUNT, count=Decimal(2), unit="모"))
    used = save(user, services.UseStock(name="두부", count=Decimal(1)))

    row = batch_html(page(web.get(LOG)), tofu.batch)

    assert "뒤에 같은 것을 고쳐 되돌릴 수 없습니다. 먼저 되돌릴 것:" in row
    assert f'href="#batch-{used.batch}"' in row
    assert "두부 고침</a>" in row
    assert "/undo/" not in row

    response = web.post(f"/undo/{tofu.batch}/", {"next": LOG})
    assert response["Location"] == f"{LOG}#batch-{tofu.batch}"


def test_a_refusal_without_a_first_batch_is_said_as_it_is() -> None:
    web, user = signed_in()
    first = save(user, services.AddShopping("우유"))
    renamed = save(user, services.UpdateShopping(first.changes[0].id, 1, name="두유"))
    save(user, services.AddShopping("우유"))

    after = web.post(f"/undo/{renamed.batch}/", {"next": LOG}, follow=True)

    reason = "같은 이름의 줄이 이미 있어 되돌릴 수 없습니다: 우유"
    assert page(after).count(reason) == 2  # 알림과 그 묶음


def test_family_undoes_the_home_batch(idp: Idp) -> None:
    _, owner = signed_in()
    saved = save(owner, records.UpdateHome(1, people=3, cannot_eat=["땅콩"]))
    family_web, family = signed_in("sub-2", home=None)
    with at_home(owner) as principal:
        join(family, records.home_info(principal).tenant, "family")

    row = batch_html(page(family_web.get(LOG)), saved.batch)

    assert "<h3>집 정보 고침</h3>" in row
    assert f'action="/undo/{saved.batch}/"' in row
    after = family_web.post(f"/undo/{saved.batch}/", {"next": LOG}, follow=True)
    assert "되돌렸습니다." in page(after)
    with at_home(owner) as principal:
        assert records.home_info(principal).cannot_eat == []


def test_long_batches_fold_and_old_ones_wait_behind_more() -> None:
    web, user = signed_in()
    big = save(user, *[services.AddStock(f"재료{n}") for n in range(7)])
    save(user, services.AddShopping("수세미", food=False))

    html = page(web.get(LOG))
    one = page(web.get(f"{LOG}?n=1"))

    assert "<h3>장 본 것 7가지</h3>" in batch_html(html, big.batch)
    assert "<summary>2개 더</summary>" in html
    assert "장보기 더함 · 식재료 아님" in html
    assert f'id="batch-{big.batch}"' not in one and 'href="?n=51"' in one


def test_the_pages_need_a_home() -> None:
    web, _ = signed_in(home=None)

    for url in ("/recipes/", "/recipes/1/", "/log/", LOG):
        assert web.get(url)["Location"] == "/"
    assert Client().get(LOG).status_code == 302


BOXED = {
    "method": "조리기",
    "text": "간장을 넣고 조린다",
    "ingredients": [{"name": "간장", "amount": "2큰술"}, {"name": "물", "amount": ""}],
    "heat": "중약불",
    "seconds": 180,
    "seconds_to": 240,
    "until": "국물이 자작해질 때까지",
}


def test_a_recipe_of_texts_and_fields_is_read() -> None:
    web, user = signed_in()
    saved = save(user, records.AddRecipe("조림", 2, steps=["두부를 썬다.", BOXED, "담는다."]))

    html = page(web.get(f"/recipes/{saved.changes[0].id}/"))

    listed = html.split('<ol class="pt-steps">')[1].split("</ol>")[0]
    order = [
        "<li><span>두부를 썬다.</span></li>",
        "조리기 · 중약불 · 3–4분",
        "<li>간장 2큰술</li>",
        "<li>물</li>",
        "간장을 넣고 조린다",
        "끝낼 상태</span> 국물이 자작해질 때까지",
        "<li><span>담는다.</span></li>",
    ]
    places = [listed.index(part) for part in order]
    assert places == sorted(places)


def test_a_change_of_boxed_steps_is_shown_and_undone() -> None:
    web, user = signed_in()
    saved = save(user, records.AddRecipe("조림", 2, steps=[BOXED]))
    number = int(saved.changes[0].id)
    edited = save(user, records.UpdateRecipe(str(number), 1, steps=[{**BOXED, "heat": "약불"}]))

    html = page(web.get(LOG))
    assert "순서 고침" in batch_html(html, edited.batch)
    web.post(f"/undo/{edited.batch}/", {"next": LOG})

    held = recipe(user, number)
    assert held is not None and held.steps == [BOXED]
    assert "되돌림: 조림 레시피 고침" in page(web.get(LOG))
