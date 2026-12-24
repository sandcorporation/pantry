# 바깥 이미지는 amd64·arm64 목록 digest 로 고정한다(config/tests/test_deploy.py 가 지킨다).
FROM mirror.gcr.io/library/python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604 AS build
COPY --from=ghcr.io/astral-sh/uv:0.12@sha256:3af4716e991d6956a41e573eab705d0ee08500cd829ed30293eb8472f372c65a /uv /usr/local/bin/uv
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /app
ENV UV_PROJECT_ENVIRONMENT=/opt/venv UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev

FROM mirror.gcr.io/library/python:3.14-slim@sha256:f57c4c23b985d95deea5bc5249e2f9c8a512b4cc9d5d3fd31900cbd2f5f0a604
WORKDIR /app
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY --from=build /opt/venv /opt/venv
# 이미지에 들어갈 파일은 .dockerignore 허용 목록 한 곳에서만 정한다.
COPY . ./
# 운영 이미지에는 dev 의존(pytest 등)이 없다.
# 시작할 때의 설정 검사를 지나게 하는 자리값이다(이 줄에서만).
RUN PRIVACY_URL=x TERMS_URL=x PRIVACY_DATE=2000-01-01 TERMS_DATE=2000-01-01 \
    python -c 'import django, sandcorp_kit, config.wsgi' && ! python -c 'import pytest' 2>/dev/null
RUN useradd --system --uid 10001 app
USER app
EXPOSE 8000
CMD ["gunicorn", "config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "2", "--no-control-socket", "--access-logfile", "-"]
