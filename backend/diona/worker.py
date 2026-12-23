"""Persistent worker: claims durable jobs and runs them. Safe to run many copies."""
import logging
import os
import signal
import socket
import threading

from . import actions, queue, review, runtime, telemetry
from .db import session_scope
from .orchestrator import SYSTEM_JOBS, register_agents

logger = logging.getLogger("diona.worker")


def _dispatch(kind: str, payload: dict, attempt: int):
    if kind == "agent_task":
        runtime.run_task(payload["task_id"], attempt)
    elif kind == "review_action":
        review.run(payload["action_id"])
    elif kind == "execute_action":
        actions.execute(payload["action_id"])
    else:
        with session_scope() as db:
            SYSTEM_JOBS[kind](db, payload)


def run_once(worker: str) -> bool:
    with session_scope() as db:
        job = queue.claim(db, worker)
    if not job:
        return False
    stop = threading.Event()

    def beat():
        while not stop.wait(60):
            with session_scope() as db:
                queue.heartbeat(db, job.id, worker)

    threading.Thread(target=beat, daemon=True).start()
    try:
        _dispatch(job.kind, job.payload, job.attempts)
    except Exception as error:
        if not isinstance(error, queue.Defer):
            logger.exception("job %s (%s) failed", job.id, job.kind)
            if job.kind == "agent_task":
                runtime.task_crashed(job.payload["task_id"], f"{type(error).__name__}: {error}",
                                     job.attempts >= job.max_attempts)
        with session_scope() as db:
            queue.fail(db, job.id, worker, error)
    else:
        with session_scope() as db:
            queue.complete(db, job.id, worker)
    finally:
        stop.set()
    return True


def drain(worker: str = "drain", limit: int = 100) -> int:
    n = 0
    while n < limit and run_once(worker):
        n += 1
    return n


def main():
    logging.basicConfig(level=logging.INFO)
    telemetry.setup()
    with session_scope() as db:
        register_agents(db)
    stopping = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopping.set())
    signal.signal(signal.SIGINT, lambda *_: stopping.set())

    def loop(index: int):
        name = f"{socket.gethostname()}:{os.getpid()}:{index}"
        while not stopping.is_set():
            try:
                if not run_once(name):
                    stopping.wait(2)
            except Exception:
                logger.exception("worker loop error")
                stopping.wait(5)

    threads = [threading.Thread(target=loop, args=(i,)) for i in range(int(os.getenv("WORKER_CONCURRENCY", "3")))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


if __name__ == "__main__":
    main()
