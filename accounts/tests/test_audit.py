"""감사 기록은 추가만 된다 — 메일, `sub` 원문, 도구 인자의 값, 「못 먹는 것」 값을 남기지 않는다.
도구 호출의 로그에도 남지 않는다.

도구는 등록부에서 읽는다. 새 도구는 시험을 고치지 않아도 입력 스키마의 모든 글 칸에
표지(`ARG`)를 채워 부른다.
"""

import logging
from typing import Any

import pytest
from django.apps import apps
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.mcp.registry import Tool, all_tools

from accounts.homes import create_home
from config.tests.support import ALL_SCOPES, Idp, at_home, call
from stock import access, records, services

SUB = "subject-raw-7f3a9c"
NO_HOME_SUB = "subject-raw-51d2be"
EMAIL = "audit-person@example.test"
ARG = "감사금지인자7q"
AVOID_FOOD = "감사금지못먹는것7q"
NICKNAME = "감사금지별명7q"
FORBIDDEN = (SUB, NO_HOME_SUB, EMAIL, ARG, AVOID_FOOD, NICKNAME)


def _write_avoid_foods(owner: User) -> None:
    """웹 주체로 저장 서비스를 지나 `AVOID_FOOD` 를 저장한다.

    MCP 도구(`update_home`)는 등록부를 도는 호출이 저절로 지난다.
    """
    with at_home(owner) as principal:
        version = records.home_info(principal).version
        diner = services.Diner(NICKNAME, [AVOID_FOOD], [AVOID_FOOD])
        change = services.UpdateHome(version=version, cannot_eat=[AVOID_FOOD], diners=[diner])
        services.apply_changes(principal, [change])
        assert records.home_info(principal).cannot_eat == [AVOID_FOOD]


def _audit_rows() -> str:
    models = apps.get_app_config("kit_audit").get_models()
    return "\n".join(str(row) for model in models for row in model._base_manager.values())


def _filled(schema: dict[str, Any], defs: dict[str, Any]) -> object:
    """스키마를 지나는 값 — 선택 칸까지 다 채우고, 자유로운 글 칸은 모두 표지다."""
    if "$ref" in schema:
        return _filled(defs[schema["$ref"].rsplit("/", 1)[1]], defs)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    for union in ("anyOf", "oneOf"):
        if union in schema:
            return _filled(next(s for s in schema[union] if s.get("type") != "null"), defs)
    match schema.get("type"):
        case "object":
            if "properties" in schema:
                return {k: _filled(v, defs) for k, v in schema["properties"].items()}
            return {"key": _filled(schema.get("additionalProperties") or {}, defs)}
        case "array":
            count = max(schema.get("minItems", 1), 1)
            return [_filled(schema.get("items", {}), defs) for _ in range(count)]
        case "integer" | "number":
            return max(schema.get("minimum", 1), 1)
        case "boolean":
            return True
        case "string" if schema.get("format") == "date":
            return "2026-12-25"
        case "string" if schema.get("format") == "date-time":
            return "2026-12-25T00:00:00+09:00"
        case _:
            return ARG


def _arguments(tool: Tool) -> list[dict[str, object]]:
    """스키마에 맞는 인자, 그리고 거절될 인자(모든 칸이 글 하나, 모르는 칸)."""
    schema = tool.input_schema()
    valid = _filled(schema, schema.get("$defs", {}))  # type: ignore[arg-type]
    assert isinstance(valid, dict)
    wrong: dict[str, object] = dict.fromkeys(valid, ARG)
    return [valid, {**wrong, "unexpected": ARG}]


def test_registry_walk_sees_the_tools() -> None:
    assert {"apply_changes", "get_pantry"} <= {tool.name for tool in all_tools()}


@pytest.mark.django_db
@pytest.mark.parametrize("tool", all_tools(), ids=lambda tool: tool.name)
def test_audit_of_every_tool_keeps_no_values(
    idp: Idp, tool: Tool, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    web = Client()
    owner = idp.login(web, SUB, EMAIL)
    create_home(owner, "우리 집", 2)
    _write_avoid_foods(owner)
    # 로그인 서버는 `pantry.diners` 를 내지 않는다 — 토큰의 `pantry.write` 가 함께 뜻한다.
    issued = "pantry.write" if tool.scope == access.DINERS else tool.scope
    without_scope = " ".join(s for s in ALL_SCOPES.split() if s != issued)
    valid, wrong = _arguments(tool)

    accepted = call(idp.token(SUB), tool.name, valid)
    rejected = [
        call(idp.token(SUB), tool.name, wrong),
        call(idp.token(SUB, without_scope), tool.name, valid),
        call(idp.token(NO_HOME_SUB), tool.name, valid),
        call(idp.token(SUB, exp=1), tool.name, valid),
        call(idp.token(SUB, aud="https://other.example.test/mcp"), tool.name, valid),
    ]

    assert accepted.status_code == 200, accepted.content
    assert [r.status_code for r in rejected] == [200, 403, 403, 401, 401]
    assert rejected[0].json().get("error") or rejected[0].json()["result"]["isError"]
    rows = _audit_rows()
    assert tool.name in rows
    for secret in FORBIDDEN:
        assert secret not in rows
        # 토큰 주체(`sub`)·메일·도구 인자·「못 먹는 것」 값은 로그에도 없다.
        assert secret not in caplog.text
