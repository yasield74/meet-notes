import threading
import time
from datetime import datetime

from conftest import make_meeting

from meetnotes.pipeline.process import JobCancelled


def test_created_at_is_local_time(repo, queue_factory):
    make_meeting(repo.meetings_dir, "m1")
    repo.ingest_new()
    job = queue_factory(lambda *a: None).submit("m1")
    assert abs((datetime.now() - datetime.fromisoformat(job.created_at)).total_seconds()) < 5


def test_jobs_run_in_order_and_report_progress(repo, queue_factory):
    make_meeting(repo.meetings_dir, "m1")
    make_meeting(repo.meetings_dir, "m2")
    repo.ingest_new()
    ran, seen = [], []

    def runner(job, status, progress, cancelled):
        status(f"working on {job.meeting_id}")
        progress(0.5)
        ran.append((job.meeting_id, job.kind, job.options))

    q = queue_factory(runner)
    q.add_listener(lambda j: seen.append((j.id, j.status)))
    j1 = q.submit("m1", "process", speakers=3)
    q.submit("m2", "summarize", model="gemma3:12b")
    assert repo.get_meeting("m1")["status"] == "queued"
    assert q.run_pending() == 2
    assert ran == [("m1", "process", {"speakers": 3}), ("m2", "summarize", {"model": "gemma3:12b"})]
    assert q.get(j1.id).status == "done" and q.get(j1.id).progress == 1.0
    assert (j1.id, "running") in seen and (j1.id, "done") in seen
    assert repo.get_meeting("m1")["status"] == "ready"  # re-synced from the folder after the job


def test_duplicate_submit_returns_existing_job(repo, queue_factory):
    make_meeting(repo.meetings_dir, "m1")
    repo.ingest_new()
    q = queue_factory(lambda *a: None)
    a = q.submit("m1", "process")
    assert q.submit("m1", "process").id == a.id
    assert q.submit("m1", "process", speakers=2).id != a.id  # different options = new job


def test_failure_is_recorded(repo, queue_factory):
    make_meeting(repo.meetings_dir, "m1")
    repo.ingest_new()

    def runner(job, *_):
        raise RuntimeError("GPU on fire")

    q = queue_factory(runner)
    j = q.submit("m1", "transcribe")
    q.run_pending()
    j = q.get(j.id)
    assert j.status == "failed" and "GPU on fire" in j.error


def test_cancel_queued_and_running(repo, queue_factory):
    make_meeting(repo.meetings_dir, "m1")
    make_meeting(repo.meetings_dir, "m2")
    repo.ingest_new()
    started = threading.Event()

    def runner(job, status, progress, cancelled):
        started.set()
        for _ in range(200):
            time.sleep(0.02)
            if cancelled():
                raise JobCancelled()
        raise AssertionError("not cancelled in time")

    q = queue_factory(runner)
    running = q.submit("m1", "process")
    waiting = q.submit("m2", "process")
    q.cancel(waiting.id)
    assert q.get(waiting.id).status == "cancelled"
    assert repo.get_meeting("m2")["status"] == "ready"

    q.start()
    assert started.wait(5)
    q.cancel(running.id)  # cooperative: picked up at the next checkpoint
    for _ in range(100):
        if q.get(running.id).status == "cancelled":
            break
        time.sleep(0.05)
    q.stop()
    assert q.get(running.id).status == "cancelled"


def test_stale_running_job_is_recovered(repo, queue_factory):
    make_meeting(repo.meetings_dir, "m1")
    repo.ingest_new()
    q = queue_factory(lambda *a: None)
    j = q.submit("m1", "process")
    with repo.db.connect() as con:  # simulate a worker that crashed mid-job long ago
        con.execute("UPDATE jobs SET status='running', heartbeat_at='2020-01-01T00:00:00' WHERE id=?", (j.id,))
    assert q.run_pending() == 1
    assert q.get(j.id).status == "done"


def test_fresh_running_job_is_not_stolen(repo, queue_factory):
    make_meeting(repo.meetings_dir, "m1")
    repo.ingest_new()
    q = queue_factory(lambda *a: None)
    j = q.submit("m1", "process")
    from datetime import datetime

    with repo.db.connect() as con:  # another live worker owns it
        con.execute("UPDATE jobs SET status='running', heartbeat_at=? WHERE id=?",
                    (datetime.now().isoformat(timespec="seconds"), j.id))
    assert q.run_pending() == 0


def test_background_worker_thread(repo, queue_factory):
    make_meeting(repo.meetings_dir, "m1")
    repo.ingest_new()
    done = threading.Event()
    q = queue_factory(lambda *a: done.set())
    q.start()
    q.submit("m1", "summarize")
    assert done.wait(5)
    q.stop()
