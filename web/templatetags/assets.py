"""`{% asset "app/app.css" %}` — 주소에 내용에서 나온 판을 붙여 배포 뒤 옛 파일을 쓰지 않게 한다."""

import hashlib
from functools import lru_cache
from pathlib import Path

from django import template
from django.urls import reverse

from web.views import STATIC_ROOT

register = template.Library()


@lru_cache(maxsize=64)
def _digest(file: Path, modified: int) -> str:
    """`modified` 는 로컬에서 파일을 고친 것을 알아채는 열쇠다."""
    return hashlib.sha256(file.read_bytes()).hexdigest()[:12]


@register.simple_tag
def asset(path: str) -> str:
    file = STATIC_ROOT / path
    return f"{reverse('static', args=[path])}?v={_digest(file, file.stat().st_mtime_ns)}"
