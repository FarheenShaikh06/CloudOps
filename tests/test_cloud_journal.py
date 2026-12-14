import json
import pytest

from cloudops.manager.store import Store
from cloudops.cloud_journal import CloudJournal


def test_outbox_capture_is_atomic_with_source_transaction(tmp_path):
    store=Store(tmp_path/'state.db');journal=CloudJournal(store)
    with pytest.raises(RuntimeError):
        with store.connection() as db:
            db.execute("INSERT INTO events VALUES(1,'test','actual-test','{}')")
            raise RuntimeError('rollback source and trigger')
    assert journal.pending() == []
    store.event('actual-test',{'source':'unit fixture'})
    assert journal.pending()[0]['record']['payload']['source']=='unit fixture'


def test_notification_idempotency_and_checkpoint_survive_restart(tmp_path):
    store=Store(tmp_path/'state.db');journal=CloudJournal(store)
    identifier,_=store.incident('fixture',{'type':'container_crash','severity':'error'})
    row=journal.pending()[0]
    assert row['notify'] == 1
    assert journal.processed(row['event_id'],{'kind':row['kind'],'record':row['record']})
    assert not journal.processed(row['event_id'],{'kind':row['kind'],'record':row['record']})
    journal.checkpoint(row['event_id'],{'s3':'observed-etag'})
    again=CloudJournal(Store(tmp_path/'state.db'))
    assert again.pending()[0]['stages']=={'s3':'observed-etag'}
    assert not again.processed(row['event_id'],{'kind':row['kind'],'record':row['record']})
    with pytest.raises(ValueError):again.processed('unknown',{})


def test_failures_are_bounded_and_explicitly_retryable(tmp_path):
    journal=CloudJournal(Store(tmp_path/'state.db'))
    journal.enqueue('fixture','events',{'unit':'test'})
    for _ in range(8):journal.failure('fixture','fixture outage')
    assert journal.status()['outbox']=={'failed':1}
    assert journal.pending()==[]
    assert journal.retry_failed()==1
    assert journal.pending()[0]['attempts']==0


def test_resolution_archives_once_without_duplicate_notifications(tmp_path):
    store=Store(tmp_path/'state.db');journal=CloudJournal(store)
    identifier,_=store.incident('fixture',{'type':'unready','severity':'error'})
    store.update_incident(identifier,{'type':'unready','severity':'error','healthy_observations':1})
    assert len(journal.pending())==1
    store.update_incident(identifier,{'type':'unready','severity':'error','recovered_at':'fixture'},'resolved')
    assert len(journal.pending())==2
    assert sum(r['notify'] for r in journal.pending())==1


def test_routine_scaling_observations_do_not_fill_the_archive(tmp_path):
    store=Store(tmp_path/'state.db');journal=CloudJournal(store)
    store.decision('cloudops-scaler','custom',2,2,'hold fixture',{},outcome='observed')
    assert journal.pending()==[]
    change=store.decision('cloudops-scaler','custom',2,3,'scale fixture',{})
    store.finish(change,'verified_ready')
    assert journal.pending()[0]['record']['desired']==3


def test_backfill_paginates_all_retained_history_and_resumes_without_old_notifications(tmp_path):
    path=tmp_path/'history.db';store=Store(path)
    for index in range(250):store.event('pre-integration-fixture',{'index':index})
    journal=CloudJournal(store);journal.backfill()
    assert journal.status()['backfill']['cursors']['events']==100
    reopened=CloudJournal(Store(path))
    reopened.backfill();reopened.backfill()
    assert reopened.status()['backfill']['done']
    with store.connection() as db:
        rows=db.execute("SELECT event_id,notify FROM cloud_outbox WHERE event_id LIKE 'history:events:%'").fetchall()
    assert len(rows)==250 and all(row['notify']==0 for row in rows)
    reopened.backfill()
    assert reopened.status()['outbox']['pending']==250
