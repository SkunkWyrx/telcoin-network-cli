import copy
import importlib.util
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('mainnet_readiness', ROOT/'scripts/mainnet/readiness.py')
readiness = importlib.util.module_from_spec(spec);spec.loader.exec_module(readiness)


class MainnetReadinessTests(unittest.TestCase):
    def host(self, name='mainnet-observer-1'):
        ip, digest = readiness.EXPECTED[name]
        return {'preparation':{'node_name':name,'network':'mainnet','public_ip':ip,'backup_verified':True,
                               'runtime_enabled':False,'node_info_sha256':digest},
                'node_info_sha256':digest,'service_state':'inactive','service_enabled':'masked',
                'containers_present':False,'runtime_config_present':False,'mounts':{'db':True,'identity':True},
                'identity_on_consensus_disk':True,'key_files_private':True,'time_synced':True,'swap_bytes':0,'disk_growth_enabled':True,
                'copy_fail_preflight_passes':True,'tpm_present':True}

    def test_prepared_host_is_distinct_from_runtime_launch_readiness(self):
        host = self.host()
        self.assertEqual(readiness.assess('mainnet-observer-1',host,readiness.EXPECTED['mainnet-observer-1'][0]),[])
        host['service_state']='active'
        self.assertIn('node service is not masked/inactive',readiness.assess('mainnet-observer-1',host,readiness.EXPECTED['mainnet-observer-1'][0]))

    def test_changed_identity_and_address_cannot_pass_by_rewriting_preparation_state(self):
        host=self.host();host['node_info_sha256']='f'*64;host['preparation']['node_info_sha256']='f'*64
        host['preparation']['public_ip']='192.0.2.1'
        issues=readiness.assess('mainnet-observer-1',host,'192.0.2.1')
        self.assertIn('public identity/IP changed',issues)
        self.assertIn('public identity fingerprint changed',issues)

    def test_missing_mount_keys_or_hardening_is_reported(self):
        for field,reason in [('key_files_private','private-key permissions'),('time_synced','clock'),
                             ('copy_fail_preflight_passes','Copy Fail'),('disk_growth_enabled','growth')]:
            with self.subTest(field=field):
                host=self.host();host[field]=False
                self.assertTrue(any(reason in issue for issue in readiness.assess('mainnet-observer-1',host,readiness.EXPECTED['mainnet-observer-1'][0])))

    def test_runtime_requires_mainnet_genesis_and_native_consensus_sync(self):
        host=self.host();host['service_state']='active';host['service_enabled']='enabled'
        host['rpc']={'chain_id':731,'expected_genesis_matches':True}
        host['native']={'source':'native-consensus','ready':True,'metrics_valid':True,'gossip_fresh':True,'network_ready':True,'observer':1,'sample_stale':False,'tip':100,'distance':1}
        ip=readiness.EXPECTED['mainnet-observer-1'][0]
        self.assertEqual(readiness.assess('mainnet-observer-1',host,ip,True),[])
        for path,key,value in [('rpc','chain_id',2017),('rpc','expected_genesis_matches',False),
                               ('native','observer',0),('native','distance',51),
                               ('native','gossip_fresh',False),('native','metrics_valid',False)]:
            changed=copy.deepcopy(host);changed[path][key]=value
            self.assertTrue(readiness.assess('mainnet-observer-1',changed,ip,True))

    def test_missing_native_metrics_never_claims_synced(self):
        host=self.host();host['service_state']='active';host['rpc']={'chain_id':731}
        self.assertIn('native consensus readiness failed',readiness.assess('mainnet-observer-1',host,readiness.EXPECTED['mainnet-observer-1'][0],True))

    def test_guest_program_compiles_and_only_stats_private_keys(self):
        script=readiness.GUEST_CHECK.replace('__RUNTIME__','True').replace('__GENESIS__','None').replace('__SERVICE__',repr('telcoin-observer.service'))
        compile(script.split("<<'CHECK'\n",1)[1].rsplit('\nCHECK',1)[0],'<guest>','exec')
        self.assertIn('p.stat().st_mode',script)
        self.assertNotIn("'secret', 'show'",Path(readiness.__file__).read_text())

    def test_wrong_subscription_prevents_guest_calls(self):
        with patch.object(sys,'argv',['readiness']),patch.object(readiness,'az',return_value={'id':'other'}),patch.object(readiness,'guest') as guest:
            with self.assertRaisesRegex(RuntimeError,'Wrong subscription'):readiness.main()
            guest.assert_not_called()

    def test_report_never_claims_public_launch_ready(self):
        calls=[]
        def azure(*args):
            calls.append(args)
            if args[:2]==('account','show'):return {'id':readiness.SUBSCRIPTION}
            if args[:3]==('network','public-ip','show'):
                name=args[args.index('-n')+1]
                if name=='mainnet-observers-public-ip':return {'ipAddress':'172.202.58.13'}
                return {'ipAddress':readiness.EXPECTED[name[:-3]][0]}
            if args[:3]==('keyvault','secret','list'):
                suffix='bls-passphrase' if args[-1]=='oprail-mainnet-keys' else 'identity-backup'
                return [{'name':f'observer-{i:02d}-{suffix}','attributes':{'enabled':True}} for i in (1,2)]
            raise AssertionError(args)
        with patch.object(sys,'argv',['readiness']),patch.object(readiness,'az',side_effect=azure), \
             patch.object(readiness,'guest',side_effect=lambda name,*_:self.host(name)), \
             patch.object(readiness.socket,'getaddrinfo',return_value=[]),patch('builtins.print') as output:
            self.assertEqual(readiness.main(),0)
        report=json.loads(output.call_args.args[0])
        self.assertTrue(report['hosts_prepared'])
        self.assertFalse(report['launch_ready'])
        self.assertFalse(report['public_rpc']['dns_points_to_frontend'])
        self.assertTrue(all(c[:3]!=('keyvault','secret','show') for c in calls))
