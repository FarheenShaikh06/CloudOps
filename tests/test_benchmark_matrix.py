from scripts.benchmark_matrix import completed,plan


def test_matrix_has_three_unique_repetitions_with_rotated_orders():
    rows=plan()
    assert len(rows)==len(set(rows))==63
    assert {s:sum(r[0]==s for r in rows) for s in ('scaling','routing','healing','integrated')}=={'scaling':9,'routing':9,'healing':42,'integrated':3}
    assert rows[0][1]=='fixed' and rows[3][1]=='hpa' and rows[6][1]=='custom'


def test_resume_preserves_unfavorable_completed_results_and_retries_failed_harness():
    item=('scaling','fixed',1,None)
    actual={'scenario':'scaling','configuration':'fixed','repetition':1,'status':'completed','metrics':{'failed_requests':10}}
    assert completed([actual],item)
    assert not completed([{**actual,'status':'failed'}],item)
    assert not completed([{**actual,'cleanup_error':'not restored'}],item)


def test_integrated_resume_requires_actual_combined_acceptance():
    actual={'scenario':'integrated','configuration':'adaptive','repetition':1,'status':'completed'}
    assert not completed([actual],('integrated','adaptive',1,None))
    actual['validation']={'integrated':{'protocol_passed':True,'passed':False}}
    assert completed([actual],('integrated','adaptive',1,None))


def test_valid_healing_protocol_with_unfavorable_result_is_not_rerun_until_favorable():
    actual={'scenario':'healing','configuration':'native_crash','repetition':1,'status':'completed','validation':{'healing':{'protocol_passed':True,'passed':False}}}
    assert completed([actual],('healing','native',1,'crash'))
