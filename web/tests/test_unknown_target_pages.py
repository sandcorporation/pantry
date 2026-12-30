"""모르는 대상이 든 묶음이 있을 때의 화면."""

import pytest
from django.contrib.auth.models import User
from django.test import Client

from config.tests.support import at_home
from stock import services
from stock.models import Batch, StockItem
from stock.tests.test_unknown_target import HIDDEN, UNKNOWN, add_unknown, unknown_batch
from web.tests.test_record_pages import LOG, batch_html, save, stew
from web.tests.test_stock_pages import fields, page, signed_in

pytestmark = pytest.mark.django_db

SCREENS = ("/", "/shopping/", "/recipes/", "/log/", LOG)


def latest(user: User) -> int:
    with at_home(user):
        return Batch.objects.order_by("-pk").values_list("pk", flat=True)[0]


def spoil(user: User, batch: int | None) -> None:
    with at_home(user):
        add_unknown(batch)


def opened(web: Client, url: str) -> str:
    response = web.get(url)
    assert response.status_code == 200, url
    html = page(response)
    assert HIDDEN not in html
    return html


def test_every_screen_opens_and_the_changes_say_why() -> None:
    web, user = signed_in()
    number = stew(user)
    tofu = save(user, services.AddStock("두부"))
    row = tofu.changes[0].id
    renamed = save(user, services.UpdateStock(row, 1, name="순두부"))
    spoil(user, renamed.batch)
    with at_home(user):
        alone = unknown_batch(user)
    milk = save(user, services.AddStock("우유"))

    for url in (*SCREENS, f"/recipes/{number}/"):
        opened(web, url)
    html = opened(web, LOG)

    mixed = batch_html(html, renamed.batch)
    assert UNKNOWN in mixed and "순두부" in mixed and "/undo/" not in mixed
    hidden = batch_html(html, alone)
    assert "<h3>볼 수 없는 변경</h3>" in hidden
    assert UNKNOWN in hidden and "/undo/" not in hidden
    blocked = batch_html(html, tofu.batch)
    assert f'먼저 되돌릴 것: <a href="#batch-{renamed.batch}">' in blocked
    assert f'action="/undo/{milk.batch}/"' in batch_html(html, milk.batch)


@pytest.mark.parametrize("kind", ["mixed", "alone"])
def test_sending_undo_changes_nothing_and_says_why(kind: str) -> None:
    web, user = signed_in()
    saved = save(user, services.AddStock("두부"))
    if kind == "mixed":
        spoil(user, saved.batch)
        number = saved.batch
    else:
        with at_home(user):
            number = unknown_batch(user)

    after = web.post(f"/undo/{number}/", {"next": LOG}, follow=True)

    assert after.status_code == 200
    html = page(after)
    assert UNKNOWN in html.split('id="notice"')[1] and HIDDEN not in html
    with at_home(user):
        assert [item.name for item in StockItem.objects.all()] == ["두부"]


@pytest.mark.parametrize("url", ["/", "/recipes/"])
def test_a_notice_offers_no_undo_for_it(url: str) -> None:
    web, user = signed_in()
    web.post("/add/", fields(name="두부", version=""))
    spoil(user, latest(user))

    html = opened(web, url)

    assert 'id="notice"' in html and "/undo/" not in html


def test_the_finished_shopping_panel_offers_no_undo_for_it() -> None:
    web, user = signed_in()
    saved = save(user, services.AddShopping("우유"))
    web.post(f"/shopping/{saved.changes[0].id}/check/", {"checked": "1"})
    web.post("/shopping/finish/")
    spoil(user, latest(user))

    html = opened(web, "/shopping/")

    assert "우유" in html and "/undo/" not in html
