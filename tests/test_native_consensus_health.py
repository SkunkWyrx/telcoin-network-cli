import copy
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('native_health',ROOT/'scripts/pool/native_health.py')
native=importlib.util.module_from_spec(spec);spec.loader.exec_module(native)
POLICY=json.loads((ROOT/'infra/pool/mainnet-native-health.json').read_text())


def exposition(tip=100,executed=99,mode=1):
    return ('# HELP tn_node_mode current role\n'
            f'tn_node_latest_gossip_consensus_height {tip}\n'
            f'tn_node_last_executed_consensus_height {executed}\n'
            f'tn_node_consensus_sync_distance {max(tip-executed,0)}\n'
            f'tn_node_mode{{mode="cvv_active"}} 0\n'
            f'tn_node_mode{{mode="observer"}} {mode}\n')


def observation(tip=100,executed=99):
    return dict(native.metrics(exposition(tip,executed)),rpc_healthy=True,metrics_valid=True,network_ready=True,
                chain_id=731,genesis_hash=POLICY['genesis_hash'],height=2)


def status(ready=False,executed=100,**values):
    return dict(rpc_healthy=True,draining=False,sample_stale=False,ready=ready,executed=executed,
                height=2,metrics_valid=True,observer=1,**values)


class NativeMetricsTests(unittest.TestCase):
    def test_parse_gauges_and_observer_label(self):
        self.assertEqual(native.metrics(exposition()),{'tip':100,'executed':99,'distance':1,'observer':1})

    def test_missing_duplicate_nan_negative_and_inconsistent_metrics_fail(self):
        for text in (exposition().replace('tn_node_last_executed_consensus_height 99\n',''),
                     exposition()+'tn_node_consensus_sync_distance 1\n',
                     exposition().replace('height 100','height NaN'),
                     exposition().replace('distance 1','distance -1'),
                     exposition().replace('distance 1','distance 9')):
            with self.subTest(text=text),self.assertRaises(ValueError):native.metrics(text)

    def test_zero_tip_and_static_positive_tip_are_not_initially_healthy(self):
        tracker=native.Tracker(POLICY)
        for t in range(0,100,5):
            self.assertFalse(tracker.update(observation(0,0),t)['ready'])
        tracker=native.Tracker(POLICY)
        for t in range(0,100,5):self.assertFalse(tracker.update(observation(),t)['ready'])

    def test_tip_advancement_warms_then_hysteresis_recovers_lag(self):
        tracker=native.Tracker(POLICY)
        self.assertFalse(tracker.update(observation(100,100),0)['ready'])
        self.assertFalse(tracker.update(observation(101,101),5)['ready'])
        self.assertFalse(tracker.update(observation(102,102),10)['ready'])
        self.assertTrue(tracker.update(observation(103,103),15)['ready'])
        self.assertTrue(tracker.update(observation(200,103),20)['ready'])
        self.assertFalse(tracker.update(observation(201,103),25)['ready'])
        self.assertFalse(tracker.update(observation(202,202),30)['ready'])
        self.assertFalse(tracker.update(observation(203,203),35)['ready'])
        self.assertTrue(tracker.update(observation(204,204),40)['ready'])

    def test_stalled_gossip_fails_even_at_zero_distance_and_with_peers(self):
        tracker=native.Tracker(POLICY)
        for t in range(4):result=tracker.update(observation(100+t,100+t),t*5)
        self.assertTrue(result['ready'])
        tracker.update(observation(103,103),80)
        result=tracker.update(observation(103,103),85)
        self.assertFalse(result['ready']);self.assertEqual(result['distance'],0)
        self.assertIn('gossip-not-advancing',result['reason'])

    def test_restart_drop_resets_freshness_and_missing_metrics_fail_immediately(self):
        tracker=native.Tracker(POLICY)
        for t in range(4):tracker.update(observation(100+t,100+t),t*5)
        result=tracker.update(observation(0,0),20)
        self.assertFalse(result['ready']);self.assertIsNone(result['gossip_age_seconds'])
        for t in range(4):tracker.update(observation(200+t,200+t),25+t*5)
        value=observation(204,204);value['metrics_valid']=False
        self.assertFalse(tracker.update(value,50)['ready'])

    def test_wrong_network_or_role_never_enters_strict_readiness(self):
        for key,value in [('rpc_healthy',False),('observer',0),('network_ready',False)]:
            tracker=native.Tracker(POLICY)
            for t in range(5):
                sample=observation(100+t,100+t);sample[key]=value
                result=tracker.update(sample,t*5)
                self.assertFalse(result['ready'])


class FallbackSelectionTests(unittest.TestCase):
    def test_all_behind_retains_highest_executed_responder(self):
        selected,degraded,_=native.desired_selection({'one':status(executed=100),'two':status(executed=200)})
        self.assertEqual(selected,['two']);self.assertTrue(degraded)
        self.assertFalse(status()['ready'])

    def test_strict_ready_nodes_win_and_unhealthy_rpc_or_draining_cannot_be_fallback(self):
        self.assertEqual(native.desired_selection({'one':status(True,100),'two':status(False,200)})[0],['one'])
        dead=status(executed=300);dead['rpc_healthy']=False
        draining=status(executed=400);draining['draining']=True
        wrong_role=status(executed=500);wrong_role['observer']=0
        self.assertEqual(native.desired_selection({'one':status(),'dead':dead,'draining':draining,'wrong':wrong_role})[0],['one'])

    def test_handoff_overlaps_old_fallback_until_new_probe_can_become_healthy(self):
        selection=native.Selection(30)
        states={'one':status(executed=100),'two':status(executed=200)}
        self.assertEqual(selection.update(states,0)['selected'],['two'])
        states['one']['ready']=True
        self.assertEqual(selection.update(states,5)['selected'],['one','two'])
        self.assertEqual(selection.update(states,34)['selected'],['one','two'])
        self.assertEqual(selection.update(states,36)['selected'],['one'])

    def test_missing_peer_during_handoff_does_not_drop_previous_responder_immediately(self):
        selection=native.Selection(30)
        selection.update({'one':status(executed=100),'two':status(executed=200)},0)
        self.assertEqual(selection.update({'one':status(True)},5)['selected'],['one','two'])

    def test_coordinator_failure_keeps_responsive_survivor_serving_degraded(self):
        result=native.public_decision(status(),None,'two')
        self.assertTrue(result['ready']);self.assertTrue(result['degraded'])
        dead=status();dead['rpc_healthy']=False
        self.assertFalse(native.public_decision(dead,None,'two')['ready'])

    def test_strict_and_public_status_remain_distinct(self):
        local=status();cluster={'selected':['one'],'degraded':True,'reason':'all-observers-unsynced'}
        public=native.public_decision(local,cluster,'one')
        self.assertFalse(local['ready']);self.assertTrue(public['ready']);self.assertTrue(public['degraded'])
        self.assertEqual(native.response_code('/readyz',local),503)
        self.assertEqual(native.response_code('/status',local),200)
        self.assertEqual(native.response_code('/public-readyz',public),200)

    def test_stale_sampler_fails_even_if_selection_names_it(self):
        now=[0]
        config=native.settings(POLICY,'mainnet-observer-1',{'mainnet-observer-1':'http://one/status'})
        monitor=native.Monitor(config,clock=lambda:now[0])
        monitor.value=status(True);monitor.sampled=0
        monitor.cluster={'selected':['mainnet-observer-1'],'degraded':False};monitor.cluster_at=0
        now[0]=21
        self.assertFalse(monitor.response('/public-readyz')['ready'])


if __name__=='__main__':unittest.main()
