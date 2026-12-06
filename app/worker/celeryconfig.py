from celery.schedules import crontab

task_acks_late = True
worker_concurrency = 100
timezone = "Africa/Lagos"
reject_on_worker_lost = True
worker_prefetch_multiplier = 1

beat_schedule = {
    "expire-invites": {
        "task": "app.worker.tasks.invite.expire_invites",
        "schedule": crontab(minute=0),
        "options": {"priority": 2},
    }
}
