from django.conf import settings
from django.db import models


class Consent(models.Model):
    """사람이 동의한 때와 그때의 두 문서 게시일. 집에 묶이지 않는다 — 집을 지워도 남는다."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    agreed_at = models.DateTimeField()
    terms_published_on = models.DateField()
    privacy_published_on = models.DateField()

    def __str__(self) -> str:
        return f"{self.user_id}:{self.agreed_at:%Y-%m-%d}"
