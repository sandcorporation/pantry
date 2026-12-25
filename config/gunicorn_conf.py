"""운영 gunicorn 설정. 이미지의 CMD 와 `config/tests/test_access_log.py` 가 이 파일을 읽는다."""

from datetime import timedelta
from typing import Any

from gunicorn.glogging import Logger  # type: ignore[import-untyped]


class AccessLogger(Logger):  # type: ignore[misc]
    def atoms(
        self, resp: Any, req: Any, environ: dict[str, Any], request_time: timedelta
    ) -> dict[str, Any]:
        """`%(U)s` 는 퍼센트를 푼 경로라 줄바꿈이 올 수 있다 — 제어 문자는 글자로 적는다."""
        atoms: dict[str, Any] = super().atoms(resp, req, environ, request_time)
        atoms["U"] = atoms["U"].encode("unicode_escape").decode("ascii")
        return atoms


bind = "0.0.0.0:8000"
workers = 2
control_socket_disable = True
logger_class = AccessLogger
accesslog = "-"
# 요청 줄(`%(r)s`)과 참조 주소(`%(f)s`)는 적지 않는다 — 질의에 `code`·`state`·`next` 가 온다.
access_log_format = "%(m)s %(U)s %(s)s %(B)s %(M)sms"
