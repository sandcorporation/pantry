"""날마다 도는 일. `worker` 가 돌린다."""

from sandcorp_kit.jobs.registry import JobContext, periodic

from accounts import webhooks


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
