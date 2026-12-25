"""웹 로그인과 MCP 가 같은 사용자를 만든다.

키트는 두 길의 신원을 따로 둔다(`ExternalIdentity`·`FederatedSubject`). 두 첫 로그인 훅이 이
함수 하나를 지나 (발급자, `sub`)로 사용자를 찾고 없으면 만든다. 메일로는 합치지 않는다.
탈퇴·합치기로 사라진 계정은 만들지 않는다(`Departed` 를 두는 동안).
"""

import hashlib

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import User
from django.db import transaction
from sandcorp_kit.auth.social import SocialProfile
from sandcorp_kit.auth.tokens import AccessToken

from accounts import departure


def username_for(issuer: str, sub: str) -> str:
    """사용자 이름은 감사 기록의 표시 이름이 된다 — `sub` 를 되짚을 수 없는 값으로."""
    return "u-" + hashlib.sha256(f"{issuer}\n{sub}".encode()).hexdigest()[:40]


def user_named(username: str, email: str = "") -> User:
    """훅은 잠금 밖에서 겹쳐 돈다 — 사용자 이름의 유일 제약이 한 명만 남긴다."""
    user, _ = User.objects.get_or_create(
        username=username, defaults={"email": email, "password": make_password(None)}
    )
    return user


def find_or_create_user(issuer: str, sub: str, email: str = "") -> User:
    user = user_named(username_for(issuer, sub), email)
    if email and not user.email:
        user.email = email
        user.save(update_fields=["email"])
    return user


def _first_login(issuer: str, sub: str, email: str = "") -> User | None:
    """`None` 이면 키트가 거절한다(웹 로그인 실패, MCP 401)."""
    with transaction.atomic():
        # 처리 중인 탈퇴·합치기가 끝난 뒤에 표시를 본다.
        departure.hold_off()
        if departure.departed(username_for(issuer, sub)) is not None:
            return None
        return find_or_create_user(issuer, sub, email)


def on_first_social_login(profile: SocialProfile) -> User | None:
    return _first_login(profile.issuer, profile.sub, profile.email or "")


def on_first_federated_login(access: AccessToken) -> User | None:
    return _first_login(access.issuer.iss, access.sub)
