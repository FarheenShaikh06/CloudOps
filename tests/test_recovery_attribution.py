from datetime import datetime,timezone,timedelta
from cloudops.manager.recovery import verified_recovery_actor


def test_same_container_fault_expiry_is_not_labeled_kubernetes_restart():
    now=datetime.now(timezone.utc)
    data={'pod_uid':'pod','type':'unresponsive','onset_at':(now-timedelta(seconds=40)).isoformat(),'evidence':{'restarts':2}}
    pod={'status':{'containerStatuses':[{'restartCount':2,'lastState':{'terminated':{'finishedAt':(now-timedelta(hours=1)).isoformat()}}}]}}
    job={'kind':'fault','pod_uid':'pod','mode':'unresponsive','status':'applied','applied_at':(now-timedelta(seconds=40)).isoformat(),'duration_seconds':30}
    assert verified_recovery_actor(data,pod,[job])=='workload_fault_expiry_observed'
    assert verified_recovery_actor(data,pod,[])=='workload_cleared_observed'
    pod['status']['containerStatuses'][0]['restartCount']=3
    assert verified_recovery_actor(data,pod,[job])=='kubernetes_native_restart_or_replacement'


def test_actual_custom_action_and_replacement_keep_distinct_attribution():
    assert verified_recovery_actor({'action_id':10},None)=='cloudops_requested_deletion_then_kubernetes_replacement'
    assert verified_recovery_actor({'rollback_action_id':11},None)=='cloudops_rollback_then_kubernetes_rollout'
    assert verified_recovery_actor({},None)=='kubernetes_native_restart_or_replacement'
