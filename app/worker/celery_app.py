import sentry_sdk
from celery import Celery

from app.core.config import get_settings

SETTINGS = get_settings()

sentry_sdk.init(
    dsn=SETTINGS.SENTRY_SDK_DSN,
    enable_logs=True,
    traces_sample_rate=1.0,
    profiles_sample_rate=1.0,
    profile_lifecycle="trace",
)

tasks = [
    "app.worker.tasks.email",
    "app.worker.tasks.invite",
    "app.worker.tasks.log",
    "app.worker.tasks.run",
]

celery_app = Celery(
    main="celery_app",
    broker=SETTINGS.BROKER_URL,
    backend=SETTINGS.REDIS_URL,
    include=tasks,
)

celery_app.config_from_object("app.worker.celeryconfig")

# TODO: Add a task to delete expired idempotency-key
