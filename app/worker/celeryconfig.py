from celery.schedules import crontab
from kombu import Queue

task_acks_late = True
timezone = "Africa/Lagos"
reject_on_worker_lost = True
worker_prefetch_multiplier = 1

queue_arguments = {
    "x-max-priority": 10,
    "x-dead-letter-routing-key": "dlq",
    "x-dead-letter-exchange": "harbor.dlx",
}

task_queues = (
    Queue(name="harbor.dlq", exchange="harbor.dlx", routing_key="dlq"),
    Queue(
        name="harbor.app",
        exchange="harbor.direct",
        routing_key="app",
        queue_arguments=queue_arguments,
    ),
    Queue(
        name="harbor.run",
        exchange="harbor.direct",
        routing_key="run",
        queue_arguments=queue_arguments,
    ),
)

task_routes = {
    "app.worker.tasks.log.log_event": {"queue": "harbor.app"},
    "app.worker.tasks.email.send_email": {"queue": "harbor.app"},
    "app.worker.tasks.invite.expire_invites": {"queue": "harbor.app"},
    "app.worker.tasks.idempotency.delete_expired_idempotency_keys": {
        "queue": "harbor.app"
    },
    "app.worker.tasks.run.calculate_run": {"queue": "harbor.run"},
    "app.worker.tasks.run.recover_run": {"queue": "harbor.run"},
}

beat_schedule = {
    "expire-invites": {
        "task": "app.worker.tasks.invite.expire_invites",
        "schedule": crontab(minute=0),
        "options": {"priority": 2},
    },
    "recover-run": {
        "task": "app.worker.tasks.run.recover_run",
        "schedule": crontab(hour=0, minute=0),
        "options": {"priority": 4},
    },
    "delete-expired-idempotency-keys": {
        "task": "app.worker.tasks.idempotency.delete_expired_idempotency_keys",
        "schedule": crontab(minute=30, hour="*/6"),
        "options": {"priority": 1},
    },
}
