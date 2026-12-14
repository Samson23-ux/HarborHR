from app.worker.celery_app import celery_app


def declare_queues():
    with celery_app.connection_or_acquire() as conn:
        channel = conn.default_channel
        for queue in celery_app.amqp.queues.values():
            queue.bind(channel).declare()


if __name__ == "__main__":
    declare_queues()
