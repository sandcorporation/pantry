# pantry

집 식재료를 기록하고 AI 가 MCP 로 읽고 고치는 서비스. Django + PostgreSQL + `sandcorp-kit`(`core` multi·`perm`·`audit`·`auth`·`mcp`). 명세 #1.

## 구조

- `config/` 설정·URL, `accounts/` 신원과 집, `stock/` 재고 서비스와 MCP 도구(`tools.py`, 입력과 거절 까닭은 `tool_inputs.py`, 레시피 순서의 조리법 표와 검사는 `steps.py`, 1인분 칼로리 계산은 `kcal.py`, 식단 요리의 변경·읽기는 `meals.py`, 그 완료는 `completion.py`, 줄일 양의 셈(DB 를 읽지 않는다)은 `cuts.py`, 인분 비례와 쓸 재고의 셈은 `portion.py`, 식단에서 모자란 재료의 셈(DB 를 읽지 않는다)은 `shortage.py`, 식단 때문에 사는 줄의 읽기와 체크는 `meal_shopping.py`, 재고와 요리가 같이 쓰는 값 검사는 `values.py`), `web/` 화면(식단 목록·요리 상세·레시피에도 저장은 `meals.py`, 완료 확인은 `done.py`, 기록의 「만든 법」은 `how.py`, 레시피 상세와 같이 쓰는 재료·순서 조각은 `_ingredients.html`·`_steps.html`, 레시피 고치기의 순서 줄은 `step_rows.py`, 재료 줄은 `ingredient_rows.py`, 장보기의 식단 줄을 화면 값으로 바꾸기는 `meal_rows.py`, 식단 골라 넣기·요리 고치기는 `meal_form.py`, 그 재료 줄은 `meal_lines.py`(화면의 셈은 `static/app/portion.js` — 서버와 같은 표 `portion_cases.json`·`meal_says_cases.json` 으로 시험), 읽기만인 사람의 `can_edit`·고치는 화면 문·권한 거절 화면은 `refusal.py`). 시험은 `<앱>/tests/`.
- 웹과 MCP 는 같은 서비스 함수(`stock/services.py`)를 지난다. 집 자료 쓰기는 `stock/batches.py` 의 `writing()`(집 잠금 먼저) 안에서 `Draft` 로 한다(장보기 체크와 식단 줄의 체크만 묶음 없이 쓴다). 해 먹은 기록·레시피·집 정보는 `stock/records.py`(집 인원은 `HomeInfo`, 집 이름은 `Tenant.name`). 「바뀐 것」 읽기는 `stock/history.py`.
- 같은 사람 = (발급자, `sub`) — `accounts/identity.py`. 메일로 합치지 않는다.
- 집 = 활성 멤버십 하나 — `accounts/homes.py`. 요청 값으로 고르지 않는다.
- 권한: 집주인, 고치기까지(`family`), 읽기만(`reader`, 사람별만 고친다) — 역할과 이름의 짝은 `accounts/homes.py` 의 `Access`. 저장 권한(`pantry.write`·`pantry.diners`, `stock/access.py`)은 `writing()` 이 집 잠금 뒤에 지금 역할로 본다. 화면은 못 하는 것을 흐리게 두지 않고 그리지 않는다(`{% if can_edit %}`). 고치는 화면의 뷰에는 `@edit_screen`, 새 주소 이름은 `web/tests/test_access_pages.py` 의 갈래에 넣는다. 식단의 서랍은 `over_menu` 를 켠다(스크립트가 없어도 아래 메뉴 위).
- 탈퇴·합치기 알림은 `accounts/webhooks.py` → `withdrawal.py`·`merge.py`. 화면의 사람 이름은 `accounts/names.py`. 사용자를 가리키는 「누가」 칸은 `SET_NULL`.

## 명령

- `make db` / `make down` — 로컬 PostgreSQL 과 시험 DB 템플릿.
- `uv run --locked pytest -q <앱>/tests/<파일>` — 바꾼 코드에 닿는 시험만. 묶음 전체는 PR 검사에 맡긴다.
- `make lint ci-lint typecheck`

## 시험

- 시험 하나의 본문 CPU 한도 `TEST_CPU_LIMIT`(기본 1.0초, CI 1.5). 한도를 올리지 않고 원인을 줄인다.
- 고정 대기 금지, 바깥 네트워크 금지. 빠른 비밀번호 해시는 `config/settings_test.py` 에만 둔다.
- 새 환경 변수는 `.env.example`·README 에 더하고, 비면 안 되면 `docker-compose.prod.yml` 에 `${이름:?}` 로 둔다.

## CI·배포

- 날마다 도는 일은 `worker` 컨테이너(`kit_worker`)가 돌린다(감사 기록 1년 파기). 새 주기 일은 앱 `jobs.py` 의 `@periodic`.
- PR → `pr-check` → 병합 → `release`(이미지 amd64·arm64 → `production` fast-forward) → Jenkins `deploy/deploy.sh`.

## 규칙

- 공개 저장소다. 실제 도메인·호스트·IP·비밀값·사람 이름을 넣지 않는다. 예시는 `example.com`·`example.test`.
- 키트에 있는 것을 다시 짜지 않는다. 빈 곳은 sandcorp-kit 저장소에 이슈를 낸다.
- 감사 기록에 메일·`sub` 원문·도구 인자 값을 남기지 않는다.
- 화면과 문서에 자기 설명 문구를 넣지 않는다. 문서의 그림은 Mermaid.
