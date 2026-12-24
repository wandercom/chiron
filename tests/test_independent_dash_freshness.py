"""Independent host-observed due vs delivered Validator reports, no live Dash."""
import pytest
import json
from harness import dash_status
from tests.dash_status_support import write_run_root, read_rows, seat_log

def start(tmp_path):
    root=write_run_root(tmp_path/'run','fixture-freshness')
    v=dash_status.record(root,'validator','started',delivered=True)
    assert status(root)['last_agent']==v
    assert not status(root)['degraded']
    return root,v

def status(root):return dash_status.status(root)['validator']

@pytest.mark.parametrize('seat',['coder','tester','orchestrator','validator'])
def test_actual_observed_blocked_requires_fresh_validator_report(tmp_path,seat):
    root,v=start(tmp_path)
    # Host has observed a real seat transition, never a reported update.
    row=dash_status.observe(root,seat,'blocked')
    assert row['source']=='observed' and row['delivered'] is False
    assert status(root)['last_agent']==v
    assert status(root)['degraded'], 'missing Validator report after observed lane blocker'
    assert dash_status.status(root)[seat]['last_observed']==row
    fresh=dash_status.record(root,'validator','blocked','Fixture blocker assessed',delivered=True)
    assert not status(root)['degraded']
    assert status(root)['last_agent']==fresh
    assert dash_status.observe(root,seat,'blocked') is None
    assert not status(root)['degraded'], 'same host observation is not a new due report'
    failure=dash_status.record(root,'validator','progress','Fixture report failed',delivered=False,reason='failed')
    assert status(root)['degraded']
    assert status(root)['last_agent']==failure

@pytest.mark.parametrize('seat',['coder','tester','orchestrator','validator'])
def test_actual_observed_end_requires_fresh_report_without_inventing_completion(tmp_path,seat):
    root,v=start(tmp_path)
    dash_status.observe(root,seat,'started')
    assert not status(root)['degraded']
    ended=dash_status.observe(root,seat,'ended')
    assert ended['state']=='ended' and ended['source']=='observed' and ended['delivered'] is False
    assert status(root)['degraded']
    assert status(root)['last_agent']==v
    assert all(r['state']!='completed' for r in read_rows(seat_log(root,seat)))
    if seat!='validator':
        fresh=dash_status.record(root,'validator','progress','Fixture lane end assessed',delivered=True)
        assert not status(root)['degraded']
        assert status(root)['last_agent']==fresh
        assert dash_status.observe(root,seat,'ended') is None
        assert not status(root)['degraded']

def test_completed_before_validator_host_end_is_not_missing(tmp_path):
    root,v=start(tmp_path)
    done=dash_status.record(root,'validator','completed','Fixture acceptance complete',delivered=True)
    end=dash_status.observe(root,'validator','ended')
    assert end['source']=='observed'
    assert status(root)['last_agent']==done
    assert not status(root)['degraded']

def test_idle_starts_and_generic_activity_do_not_invent_agent_update(tmp_path):
    root,v=start(tmp_path)
    for seat in ('coder','tester','orchestrator'):
        dash_status.observe(root,seat,'started')
        assert not status(root)['degraded']
        dash_status.observe(root,seat,'progress')
        assert status(root)['last_agent']==v
        assert dash_status.status(root)[seat]['last_agent'] is None
    for i in range(3):
        assert status(root)['last_agent']==v
        assert not status(root)['degraded']
    assert read_rows(seat_log(root,'validator'))==[v]

def test_late_second_distinct_due_is_not_satisfied_by_earlier_delivery(tmp_path):
    root,v=start(tmp_path)
    dash_status.observe(root,'coder','blocked')
    fresh=dash_status.record(root,'validator','progress','Fixture coder blocked assessment',delivered=True)
    assert not status(root)['degraded']
    dash_status.observe(root,'tester','blocked')
    assert status(root)['degraded']
    assert status(root)['last_agent']==fresh

def test_own_validator_explicit_host_progress_is_due_not_delivered_progress(tmp_path):
    root,v=start(tmp_path)
    obs=dash_status.observe(root,'validator','progress')
    m=status(root)
    assert m['last_agent']==v
    assert m['last_observed']==obs
    assert m['degraded'] and m['reporting_due']
    assert m['last_due']['state']=='progress'
    assert m['last_due']['source']!='agent'
    fresh=dash_status.record(root,'validator','progress','Fixture actual assessment',delivered=True)
    assert status(root)['last_agent']==fresh
    assert not status(root)['degraded'] and not status(root)['reporting_due']

def test_cross_seat_due_evidence_not_falsely_labeled_validator_observation(tmp_path):
    root,v=start(tmp_path)
    obs=dash_status.observe(root,'coder','blocked')
    m=status(root)
    assert m['degraded'] and m['reporting_due']
    assert m['last_agent']==v
    assert m['last_observed'] is None, 'a coder observation must not become a Validator observation'
    assert m['last_due']['source']=='due'
    assert m['last_due']['state']=='blocked'
    assert m['last_due'].get('delivered',False) is False
    assert m['last_due']['origin_seat']=='coder'
    assert m['last_due']['schema']=='factory-dash-reporting-due/1'
    assert m['reporting_coverage']=='observed-only'
    assert dash_status.status(root)['coder']['last_observed']==obs
    fresh=dash_status.record(root,'validator','progress','Fixture actual review',delivered=True)
    assert status(root)['last_agent']==fresh
    assert not status(root)['reporting_due']


def test_unsequenced_historical_cross_seat_observation_cannot_assume_freshness(tmp_path):
    root,v=start(tmp_path)
    # Older host-observed record written without the new cross-seat ordering marker.
    row={**v,'seat':'coder','task_id':dash_status.task_id('fixture-freshness','coder'),
         'state':'blocked','summary':'','source':'observed','delivered':False,'reason':'not-attempted'}
    path=seat_log(root,'coder');path.write_text(json.dumps(row)+'\n');path.chmod(0o600)
    m=status(root)
    assert m['last_agent']==v
    assert m['degraded'] and m['reporting_coverage']=='unsequenced-observations'
    assert m['last_observed'] is None

def test_matching_late_start_does_not_clear_earlier_pending_blocker(tmp_path):
    root,v=start(tmp_path)
    dash_status.observe(root,'coder','blocked')
    original=status(root)['last_due']
    assert status(root)['reporting_due']
    dash_status.observe(root,'validator','started')
    m=status(root)
    assert m['reporting_due'] and m['degraded']
    assert m['last_due']==original
    assert m['last_agent']==v
