"""감사 기록은 추가만 된다 — 메일, `sub` 원문, 도구 인자의 값을 남기지 않는다."""

import pytest
from django.apps import apps
from django.test import Client

from accounts.homes import create_home
from config.tests.support import Idp, add_args, call

SUB = "subject-raw-7f3a9c"
NO_HOME_SUB = "subject-raw-51d2be"
EMAIL = "audit-person@example.test"
ITEM = "감사에남으면안되는품목"


def _audit_rows() -> str:
    models = apps.get_app_config("kit_audit").get_models()
    return "\n".join(str(row) for model in models for row in model._base_manager.values())


@pytest.mark.django_db
def test_audit_keeps_no_email_sub_or_tool_arguments(idp: Idp) -> None:
    web = Client()
    create_home(idp.login(web, SUB, EMAIL), "우리 집", 2)

    ok = call(idp.token(SUB), "apply_changes", add_args(ITEM))
    short_scope = call(idp.token(SUB, "pantry.read"), "apply_changes", add_args(ITEM))
    no_home = call(idp.token(NO_HOME_SUB), "apply_changes", add_args(ITEM))

    assert (ok.status_code, short_scope.status_code, no_home.status_code) == (200, 403, 403)
    rows = _audit_rows()
    assert "apply_changes" in rows
    for secret in (SUB, NO_HOME_SUB, EMAIL, ITEM):
        assert secret not in rows


@pytest.mark.django_db
def test_audit_of_rejected_tokens_keeps_no_sub(idp: Idp) -> None:
    for claims in ({"exp": 1}, {"aud": "https://other.example.test/mcp"}):
        response = call(idp.token(SUB, **claims), "apply_changes", add_args(ITEM))
        assert response.status_code == 401, response.content

    rows = _audit_rows()
    assert SUB not in rows and ITEM not in rows
