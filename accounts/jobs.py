"""날마다 도는 일. `worker` 가 돌린다."""

from importlib import import_module

from django.conf import settings
from sandcorp_kit.jobs.registry import JobContext, periodic

from accounts import deletion, webhooks


@periodic("accounts.sessions.purge", cron="10 3 * * *", scope="global", missed="run_once")
def purge_expired_sessions(run: JobContext) -> None:
    """만료된 웹 세션(안에 ID 토큰이 있다)을 지운다 — `clearsessions` 와 같은 길."""
    import_module(settings.SESSION_ENGINE).SessionStore.clear_expired()


@periodic("accounts.homes.purge_empty", cron="20 3 * * *", scope="global", missed="run_once")
def purge_empty_homes(run: JobContext) -> str:
    return f"purged={deletion.purge_empty_homes()}"


@periodic(
    "accounts.webhooks.purge",
    cron="40 3 * * *",
    scope="global",
    missed="run_once",
    timeout=600,
    retries=1,
)
def purge_webhook_records(run: JobContext) -> str:
    return f"purged={webhooks.purge()}"
