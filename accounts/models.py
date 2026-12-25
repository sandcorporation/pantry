from django.conf import settings
from django.db import models
from sandcorp_kit.core.models import Tenant


class Consent(models.Model):
    """사람이 동의한 때와 그때의 두 문서 게시일. 집에 묶이지 않는다 — 집을 지워도 남는다."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    agreed_at = models.DateTimeField()
    terms_published_on = models.DateField()
    privacy_published_on = models.DateField()

    def __str__(self) -> str:
        return f"{self.user_id}:{self.agreed_at:%Y-%m-%d}"


class WebhookReceipt(models.Model):
    """처리한 알림의 번호."""

    ID_LENGTH = 100

    event_id = models.CharField(max_length=ID_LENGTH, unique=True)
    received_at = models.DateTimeField(db_index=True)

    def __str__(self) -> str:
        return self.event_id


class EmptyHome(models.Model):
    """합치기로 사람 없이 남은 집과 비게 된 때. 날마다 도는 일이 30일 뒤에 그 집을 지운다."""

    tenant = models.OneToOneField(Tenant, on_delete=models.PROTECT, related_name="+")
    emptied_at = models.DateTimeField(db_index=True)

    def __str__(self) -> str:
        return f"{self.tenant_id}:{self.emptied_at:%Y-%m-%d}"


class Departed(models.Model):
    """사라진 계정. 늦게 온 합치기 알림이 그 계정에 집을 옮기지 않게, 알림 재시도 기간만 둔다.

    `account` 는 사용자 이름의 서버 비밀 HMAC 이다 — 메일도 `sub` 도 두지 않는다."""

    account = models.CharField(max_length=64, unique=True)
    # 합쳐 간 계정의 사용자 이름. 탈퇴면 비어 있다.
    heir = models.CharField(max_length=150, blank=True, default="")
    # 탈퇴할 때의 집 번호.
    home = models.CharField(max_length=26, blank=True, default="")
    departed_at = models.DateTimeField(db_index=True)

    def __str__(self) -> str:
        return f"{self.departed_at:%Y-%m-%d}"
