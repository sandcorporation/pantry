"""집 지우기. 키트의 표는 서로 PROTECT 로 물려 있어, 지울 표와 차례를 여기 한 곳에 적는다."""

import logging
from datetime import datetime, timedelta

from django.db import models, transaction
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.auth.models import (
    AuthorizationCode,
    ClientRoleAssignment,
    Consent,
    GrantVersion,
    RefreshToken,
    RefreshTokenFamily,
)
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotFound
from sandcorp_kit.core.models import (
    Membership,
    OpsSettingChange,
    OpsSettings,
    Outbox,
    ProcessedEvent,
    SlotBinding,
    Tenant,
)
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.jobs.models import JobRun
from sandcorp_kit.perm.check import require
from sandcorp_kit.perm.models import Invite, Role, RoleAssignment

from accounts import departure
from accounts.homes import lock_home
from accounts.models import EmptyHome
from stock.models import (
    Batch,
    Change,
    CookLog,
    HomeInfo,
    Meal,
    MealCheck,
    Recipe,
    ShoppingItem,
    StockItem,
)

log = logging.getLogger(__name__)

# 사람 없이 남은 집을 두는 기간.
EMPTY_HOME_KEEP = timedelta(days=30)

# (표, 집까지의 길). 위에서부터 지운다 — 가리키는 쪽이 가리키는 대상보다 앞이다.
# 집에 묶인 표가 늘면 여기에 더한다. 빠지면 `accounts/tests/test_deletion.py` 가 실패한다.
HOME_TABLES: tuple[tuple[type[models.Model], str], ...] = (
    (Invite, "tenant"),  # 맨 앞 — 초대 받기와 같은 잠금 차례(초대 → 집)
    (Change, "tenant"),
    (Batch, "tenant"),
    (StockItem, "tenant"),
    (ShoppingItem, "tenant"),
    (CookLog, "tenant"),
    (Recipe, "tenant"),
    (Meal, "tenant"),
    (MealCheck, "tenant"),
    (HomeInfo, "tenant"),
    (EmptyHome, "tenant"),
    (SlotBinding, "tenant"),
    (Outbox, "tenant"),
    (JobRun, "tenant"),
    (ProcessedEvent, "tenant"),
    (OpsSettings, "tenant"),
    (OpsSettingChange, "tenant"),
    (AuthorizationCode, "tenant"),
    (RefreshToken, "family__tenant"),
    (RefreshTokenFamily, "tenant"),
    (GrantVersion, "tenant"),
    (Consent, "tenant"),  # 키트 인증 서버의 클라이언트 동의(약관 동의는 `accounts.Consent`)
    (ClientRoleAssignment, "tenant"),
    (RoleAssignment, "membership__tenant"),
    (Membership, "tenant"),
    (Role, "tenant"),
)
# 감사 기록은 남긴다 — 보관 기간 파기만 지운다.
KEPT_TABLES: tuple[type[models.Model], ...] = (AuditEvent,)


def delete_home(principal: Principal, name: str) -> None:
    """지금 집의 자료를 모두 지운다(집주인). `name` 이 집 이름과 같아야 한다. 되돌릴 수 없다."""
    # 가족 역할에도 토큰 스코프에도 없다 — 집주인의 `*` 만 덮는다.
    require(principal, "home.delete")
    tenant = current_tenant()
    if principal.tenant_id != tenant.pk:
        raise NotFound("집이 없다")
    if name.strip() != tenant.name:
        raise InvalidArgs("집 이름이 다릅니다.", fields={"name": ["집 이름이 다릅니다."]})
    with transaction.atomic():
        # 진행 중인 초대 받기를 먼저 기다리고, 그다음 집을 잠가 새 행이 더 붙지 않게 한다.
        list(Invite.objects.select_for_update().values_list("pk", flat=True))
        Tenant.objects.select_for_update().get(pk=tenant.pk)
        for model, path in HOME_TABLES:
            model._base_manager.filter(**{path: tenant}).delete()
        record_change(
            "home.deleted",
            target_type="tenant",
            target_id=tenant.pk,
            changes={},
            tenant_id=tenant.pk,
        )
        Tenant.objects.filter(pk=tenant.pk).delete()


def purge_empty_homes() -> int:
    """비게 된 지 30일이 지난 집을 자료째 지우고 지운 수를 준다.

    집마다 따로 커밋한다. 실패한 집이 있으면 나머지를 마친 뒤 오류를 올린다."""
    before = now() - EMPTY_HOME_KEEP
    due = EmptyHome.objects.select_related("tenant").filter(emptied_at__lte=before)
    purged, failed = 0, []
    for note in due.order_by("pk"):
        try:
            purged += _purge_if_still_empty(note.tenant, before)
        except Exception:
            log.exception("빈 집 %s 을(를) 지우지 못했다", note.tenant_id)
            failed.append(note.tenant_id)
    if failed:
        raise RuntimeError(f"빈 집 {len(failed)}곳을 지우지 못했다: {', '.join(failed)}")
    return purged


def _purge_if_still_empty(tenant: Tenant, before: datetime) -> bool:
    with with_tenant(tenant), transaction.atomic():
        # 탈퇴·합치기와 차례대로, 잠금은 초대 받기와 같은 차례(초대 → 집)로.
        departure.one_at_a_time()
        list(Invite.objects.select_for_update().values_list("pk", flat=True))
        note = EmptyHome.objects.filter(tenant=tenant, emptied_at__lte=before)
        if not note.exists():
            return False
        lock_home(tenant.pk)
        if Membership.objects.filter(tenant=tenant, status=Membership.Status.ACTIVE).exists():
            note.delete()
            return False
        delete_home(departure.system_principal(tenant.pk), tenant.name)
        return True
