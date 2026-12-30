# pantry
집 식재료를 기록하고, 쓰는 AI가 MCP로 메뉴와 장보기를 추천하는 서비스

## 띄우기

필요한 것: `uv`, Docker. 시험에는 `node` 도 쓴다(화면의 셈 `web/tests/test_meal_math.py`).

```sh
cp .env.example .env      # 값을 채운다
set -a; . ./.env; set +a
make migrate
make run                  # http://127.0.0.1:8000
```

로컬에서는 `DJANGO_DEBUG=1`, `DJANGO_SECRET_KEY`, `OIDC_*`, `MCP_RESOURCE`, `PRIVACY_*`, `TERMS_*` 를 채우고 DB 키는 비워 둔다.

## AI 연결

1. AI 앱의 커넥터(원격 MCP) 설정에 `MCP_RESOURCE` 주소(`https://pantry.example.com/mcp`)를 더한다. 집 화면의 「내 AI 연결」에서 복사한다.
2. 웹과 같은 계정으로 로그인한다. 집이 없으면 도구가 하나도 보이지 않는다.

연결한 AI는 재고·식단·장보기·레시피·해 먹은 기록과 못 먹는 것·먹어도 되는 것·싫어하는 것을 읽고, 그 사람의 권한만큼 고친다. 먹어도 되는 것은 사람별로만 적는다.

AI 앱은 인증 서버(`OIDC_ISSUER`)의 OAuth 클라이언트로 등록돼 있어야 하고, 액세스 토큰의 `aud` 는 `MCP_RESOURCE` 다.

| 스코프 | 도구 |
| --- | --- |
| `pantry.read` | `get_pantry`, `get_recipe`, `get_meal`, `list_changes` |
| `pantry.write` | `apply_changes`, `finish_shopping`, `undo_change`, `update_home` |
| `pantry.manage` | 없음 |

`pantry.write` 토큰은 사람별을 고치는 `pantry.diners` 를 함께 갖는다. 토큰이 할 수 있는 것은 그 사람의 권한과 겹치는 만큼이다.

## 권한

| 권한 | 역할 | 고치는 것 |
| --- | --- | --- |
| 집주인 | `owner` | 모든 집 자료, 초대·내보내기·권한 바꾸기·집 지우기 |
| 고치기까지 | `family` | 모든 집 자료 |
| 읽기만 | `reader` | 사람별(별명·못 먹는 것·먹어도 되는 것·싫어하는 것) |

집주인이 집 화면의 구성원 줄과 초대 링크에서 고른다. 읽기만인 사람의 화면에는 사람별 말고는 고치는 단추·칸·링크가 없고, 고치는 주소는 403 이다. 같은 집의 두 계정을 합치면 넓은 쪽 권한이 남는다.

## 날마다 도는 일

| 작업 | 시각(한국) | 일 |
| --- | --- | --- |
| `audit.events.purge` | 03:50 | 365일이 지난 감사·보안 기록 삭제 |
| `accounts.webhooks.purge` | 03:40 | 7일이 지난 알림 번호·사라진 계정의 흔적 삭제 |
| `mcp.purge_confirm_tokens` | 03:30 | 만료된 확인 토큰 기록 삭제 |
| `accounts.homes.purge_empty` | 03:20 | 계정 합치기로 사람 없이 30일이 지난 집을 자료째 삭제 |
| `accounts.sessions.purge` | 03:10 | 만료된 웹 세션 삭제 |

운영 compose 의 `worker` 가 돌린다. 로컬에서 하나만: `uv run --locked python manage.py kit_jobs run audit.events.purge`

## 주소

| 경로 | 쓰임 |
| --- | --- |
| `/` | 로그인·집 만들기·재고 |
| `/add/`, `/stock/<번호>/` | 재고 더하기·고치기 |
| `/meals/`, `/meals/<번호>/` | 식단 목록·요리 읽기, 아래 주소에서 레시피 골라 넣기·고치기·해 먹음·지우기·언제든으로 옮기기·레시피에도 저장 |
| `/shopping/`, `/shopping/<번호>/` | 장보기 목록·더하기·고치기 |
| `/shopping/meals/check/`, `/shopping/meals/<번호>/` | 식단 때문에 사는 줄의 체크(POST)·산 양 |
| `/recipes/`, `/recipes/<번호>/` | 레시피 목록·읽기, 아래 주소에서 고치기·지우기·식단에 넣기 |
| `/log/`, `/log/<번호>/`, `/log/changes/` | 해 먹은 것·만든 법·바뀐 것 |
| `/house/` | 집 정보·구성원(집주인은 권한 바꾸기)·초대 링크·AI 연결·로그아웃, 아래 주소에서 고치기·사람 더하기와 고치기·내보내기·나가기·집 지우기 |
| `/undo/<묶음>/` | 되돌리기(POST) |
| `/invite/` | 초대 받기. 링크는 `/invite/#<토큰>` |
| `/kit/auth/social/sandcorp/callback/` | 로그인 콜백(인증 서버에 등록) |
| `/webhooks/auth/` | 계정 탈퇴·합치기 알림(POST, 인증 서버에 등록) |
| `/mcp` | MCP(POST) |
| `/.well-known/oauth-protected-resource/mcp` | 보호 자원 메타데이터 |
| `/healthz`, `/readyz` | 상태 점검 |

## 환경 변수

| 이름 | 뜻 | 꼴 |
| --- | --- | --- |
| `APP_IMAGE` | 올릴 이미지(배포 때 Jenkins 가 준다) | `ghcr.io/sandcorporation/pantry:<sha>` |
| `WEB_PORT` | 호스트에서 여는 포트(루프백) | `8000` |
| `DJANGO_SECRET_KEY` \* | 비밀 키, 50자 이상 | 임의 문자열 |
| `DJANGO_DEBUG` | 로컬에서만 `1` | |
| `DJANGO_ALLOWED_HOSTS` \* | 받는 Host(쉼표) | `pantry.example.com` |
| `DJANGO_CSRF_TRUSTED_ORIGINS` | 믿는 Origin(쉼표) | `https://pantry.example.com` |
| `SECURE_HSTS_SECONDS` | HSTS 기간(초) | `3600` |
| `TRUSTED_PROXIES` | 감사 IP 를 믿고 읽을 프록시(쉼표, IP·CIDR) | |
| `DB_NAME`, `DB_USER`, `DB_PASSWORD` \* | DB | `pantry` |
| `DB_HOST`, `DB_PORT` | 운영 compose 는 `db:5432` 로 덮는다 | |
| `OIDC_ISSUER` \* | 발급자. 토큰의 `iss` 와 끝 `/` 까지 같게 | `https://auth.example.com/` |
| `OIDC_CLIENT_ID`, `OIDC_CLIENT_SECRET` \* | 웹 로그인 클라이언트 | |
| `OIDC_JWKS_URI` \* | MCP 토큰 서명 키 | `https://auth.example.com/jwks` |
| `OIDC_ID_TOKEN_ALG` | ID 토큰 서명 방식(기본 `EdDSA`) | `RS256` |
| `OIDC_REDIRECT_URI` | 콜백 주소를 고정할 때 | `https://pantry.example.com/kit/auth/social/sandcorp/callback/` |
| `OIDC_POST_LOGOUT_REDIRECT_URI` | 인증 서버 로그아웃 뒤 돌아올 주소 | `https://pantry.example.com/` |
| `AUTH_WEBHOOK_SECRET` | 인증 서버가 알림에 서명하는 비밀값. 비면 알림을 모두 503 으로 거절한다 | |
| `MCP_RESOURCE` \* | MCP 주소이자 토큰의 `aud` | `https://pantry.example.com/mcp` |
| `MCP_ALLOWED_ORIGINS` | 브라우저에서 MCP 를 부를 Origin(쉼표) | |
| `OUTBOUND_ALLOW` | 사설망 주소로 나가는 것을 허용할 대상(쉼표) | |
| `PRIVACY_URL`, `TERMS_URL` \* | 개인정보처리방침·약관 링크. 비면 시작하지 않는다 | `https://example.com/privacy` |
| `PRIVACY_DATE`, `TERMS_DATE` \* | 두 문서의 게시일(동의와 함께 저장). 날짜 꼴이 아니면 시작하지 않는다 | `2026-01-31` |
| `BACKUP_STATUS_FILE`, `BACKUP_DESTINATION` \* | 백업 상태 파일과 백업 둘 곳 | |

\* 는 비면 운영 compose 가 멈춘다.

배포 폴더는 Jenkins 변수 `PANTRY_DEPLOY_DIR` 로 준다.
