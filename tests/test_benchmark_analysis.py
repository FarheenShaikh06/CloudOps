import pytest
from benchmarks.analysis import integrate,percentile,aggregate


def test_missing_resource_intervals_are_not_zero_or_filled_across_a_long_gap():
    samples=[{'elapsed_seconds':0,'cpu':2},{'elapsed_seconds':10,'cpu':None},{'elapsed_seconds':40,'cpu':4}]
    result=integrate(samples,'cpu',0,50)
    assert result['integral']==60
    assert result['coverage_seconds']==20
    assert result['average']==3 and result['coverage_fraction']==.4


def test_percentile_uses_raw_values_and_empty_data_remains_unavailable():
    assert percentile([4,1,3,2],.75)==3.25
    assert percentile([],.95) is None


def test_out_of_order_or_nonfinite_telemetry_is_rejected():
    for stamps in ([2,1],[0,float('nan')]):
        with pytest.raises(ValueError,match='finite ordered'):
            integrate([{'elapsed_seconds':t,'cpu':1} for t in stamps],'cpu',0,10)


def test_failed_attempts_remain_visible_in_repetition_summary():
    rows=[{'scenario':'scaling','configuration':'fixed','id':'one','status':'completed','metrics':{'latency':10}},
          {'scenario':'scaling','configuration':'fixed','id':'two','status':'completed','metrics':{'latency':30}},
          {'scenario':'scaling','configuration':'fixed','id':'three','status':'failed','metrics':{}}]
    result=aggregate(rows)[0]
    assert result['attempts']==3 and result['incomplete_runs']==1
    assert result['metrics']['latency']['mean']==20
    assert result['metrics']['latency']['sd']==pytest.approx(14.1421356237)
    assert result['run_ids']==['one','two','three']
