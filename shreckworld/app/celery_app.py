from celery import Celery, Task
from app.services.maintenance_gate import lock

from app.core.config import get_settings

class MaintenanceTask(Task):
    abstract = True

    def __call__(self, *args, **kwargs):
        with lock(get_settings().media_root, wait=True):
            return super().__call__(*args, **kwargs)


settings = get_settings()
celery_app = Celery(
    "shreckworld", task_cls=MaintenanceTask,
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    # Workers start from this module without importing the HTTP routers that
    # lazily import tasks when an indexing request is submitted.
    include=["app.tasks.embedding", "app.tasks.agent", "app.tasks.game_engine", "app.tasks.book_map", "app.tasks.architect_learn_ontology", "app.tasks.shrecktables"],
)
celery_app.conf.update(
    task_always_eager=settings.celery_task_always_eager,
    task_routes={
        "shreckworld.embed.*": {"queue": "shreckworld_embedding"},
        "shreckworld.agent.*": {"queue": "shreckworld_agent"},
        "shreckworld.game_engine.*": {"queue": "shreckworld_agent"},
        "shreckworld.book_map.*": {"queue": "shreckworld_agent"},
        "shreckworld.architect.*": {"queue": "shreckworld_agent"},
        "shreckworld.shrecktables.*": {"queue": "shreckworld_agent"},
    },
)

celery_app.conf.beat_schedule = {
    "shrecktables-post-meet-reconciliation": {
        "task": "shreckworld.shrecktables.reconcile",
        "schedule": 900.0,
    },
}
