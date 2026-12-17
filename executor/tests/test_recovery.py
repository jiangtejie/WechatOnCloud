import time

import pytest

from app.db import SCHEMA, connect
from app.panel import HumanViewerActive, InstanceNotRunning, RateLimited
from app.runner import Runner
from app.store import TaskStore


def test_upgrade_historical_manual_record(tmp_path):
    path = tmp_path / 'old.db'
    conn = connect(path)
    conn.executescript(SCHEMA)
    conn.execute("""INSERT INTO tasks(id,idempotency_key,account,contact,contact_norm,kind,payload,state,
        last_step,fail_reason,created_at,updated_at) VALUES('a','1','acc','t','t','text','{}','cancelled',
        'MANUAL_NOT_SENT','MANUAL_NOT_SENT',1,3)""")
    conn.execute("""INSERT INTO task_events(task_id,step,level,detail,created_at) VALUES
        ('a','PREFLIGHT','info',NULL,1),('a','MANUAL','warn','viewer busy',2),
        ('a','MANUAL_NOT_SENT','info','MANUAL_NOT_SENT',3)""")
    conn.close()
    store = TaskStore(path)
    store.init()
    store.init()
    row = store.get_task('a')
    assert (row.failure_step, row.original_failure, row.fail_reason) == ('PREFLIGHT', 'viewer busy', 'MANUAL_NOT_SENT')


def test_expired_worker_cannot_revive_lease(store, make_req):
    task = store.create_task(make_req())
    store.lease_next('w', now=1)
    assert not store.heartbeat(task.id, 'w', now=62)
    assert not store.mark_sending(task.id, 'w', now=62)


def test_crashed_after_sending_keeps_failure(store, make_req):
    task = store.create_task(make_req())
    store.lease_next('w', now=1)
    assert store.mark_sending(task.id, 'w', now=2)
    store.expire_leases(now=62)
    row = store.resolve_manual(task.id, 'sent')
    assert row.failure_step == 'SENDING' and row.original_failure == 'LEASE_EXPIRED_AFTER_SENDING'
    assert store.lease_next('w') is None


class BlockedPanel:
    error = HumanViewerActive(1)

    def preflight(self, *args):
        raise self.error


def test_busy_wait_survives_restart_without_spending_attempts(store, make_req, monkeypatch):
    task = store.create_task(make_req())
    now = 1000
    monkeypatch.setattr(time, 'time', lambda: now)
    for count, delay in enumerate((5, 10, 20, 30, 30), 1):
        runner = Runner(store, BlockedPanel(), None, 'worker')
        row = runner.run_once()
        assert (row.state, row.attempts) == ('pending', 0)
        assert (row.wait_count, row.next_attempt_at, row.wait_deadline) == (count, now + delay, 1600)
        store = TaskStore(store.db_path)
        store.init()
        assert store.lease_next('early', now=now + delay - 1) is None
        now += delay
    resumed = store.lease_next('free')
    assert resumed.id == task.id and resumed.attempts == 1
    assert resumed.next_attempt_at is None and resumed.fail_reason is None
    assert store.transition(task.id, 'free', 'verified', 'VERIFIED_DRY_RUN')
    assert store.get_task(task.id).wait_deadline is None


@pytest.mark.parametrize('error,delay', [(RateLimited(38.2), 39), (InstanceNotRunning('offline'), 5)])
def test_wait_does_not_block_other_accounts(client, make_req, monkeypatch, error, delay):
    store = client.app.state.store
    task = store.create_task(make_req())
    panel = BlockedPanel()
    panel.error = error
    monkeypatch.setattr(time, 'time', lambda: 1000)
    Runner(store, panel, None, 'worker').run_once()
    other = store.create_task(make_req(account='abcdef1234'))
    assert store.lease_next('other').id == other.id
    url = '/tasks/' + task.id
    headers = {'Authorization': 'Bearer test-token'}
    row = client.get(url, headers=headers).json()
    assert (row['waitCount'], row['nextAttemptAt'], row['waitDeadline']) == (1, 1000 + delay, 1600)
    cancelled = client.post(url + '/cancel', headers=headers).json()
    assert cancelled['state'] == 'cancelled' and cancelled['nextAttemptAt'] is None
    assert store.lease_next('late', now=1700) is None


def test_expired_wait_never_executes_and_preserves_failure(client, make_req, monkeypatch):
    store = client.app.state.store
    task = store.create_task(make_req(callbackUrl='https://example.com/callback'))
    monkeypatch.setattr(time, 'time', lambda: 1000)
    runner = Runner(store, BlockedPanel(), None, 'worker')
    runner.run_once()
    monkeypatch.setattr(time, 'time', lambda: 1600)
    assert runner.run_once() is None
    assert runner.run_once() is None
    assert len(store.list_callbacks()) == 1
    assert not store.get_task(task.id).send_attempted
    store.resolve_manual(task.id, 'not_sent')
    row = client.get('/tasks/' + task.id, headers={'Authorization': 'Bearer test-token'}).json()
    assert 'viewer' in row['originalFailure'] and 'WAIT_TIMEOUT' in row['originalFailure']
    assert row['failureStep'] == 'HUMAN_OCCUPIED'
    assert row['failReason'] == 'MANUAL_NOT_SENT'


def test_manual_reason_and_stage_survive_resolution(client, make_req):
    store = client.app.state.store
    task = store.create_task(make_req())
    store.lease_next('w')
    store.set_step(task.id, 'w', 'PICKING')
    store.transition(task.id, 'w', 'manual', 'MANUAL', 'title mismatch')
    store.resolve_manual(task.id, 'not_sent', 'cancelled by operator')
    row = client.get('/tasks/' + task.id, headers={'Authorization': 'Bearer test-token'}).json()
    assert row['originalFailure'] == 'title mismatch'
    assert row['failureStep'] == 'PICKING'
    assert row['failReason'] == 'cancelled by operator'


def test_no_second_send_or_defer_after_write_ahead(store, make_req):
    task = store.create_task(make_req())
    leased = store.lease_next('w')
    assert store.mark_sending(task.id, 'w')
    assert not store.mark_sending(task.id, 'w')
    Runner(store, BlockedPanel(), None, 'w')._defer(leased, 'RATE_LIMITED', 'busy')
    row = store.get_task(task.id)
    assert (row.state, row.attempts, row.next_attempt_at) == ('manual', 1, None)
    assert store.lease_next('w') is None
