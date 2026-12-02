import hashlib
import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

DIRECTORY = Path(__file__).resolve().parents[1] / 'scripts/mainnet'


def load(name):
    with patch.object(sys, 'path', [str(DIRECTORY), *sys.path]):
        spec = importlib.util.spec_from_file_location(name.replace('-', '_'), DIRECTORY / (name + '.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


launcher = load('start-prepared')
stage = load('stage-release')
prepare = load('prepare-runtime')
activate = load('activate')
public = load('prepare-public-rpc')


class MainnetRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.paths = lambda path, *rest: self.root / Path(path, *rest).as_posix().lstrip('/')
        self.patch = patch.object(launcher, 'Path', side_effect=self.paths)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        identity = self.paths('/var/lib/telcoin/node-info.yaml')
        identity.parent.mkdir(parents=True)
        identity.write_text('public ceremony identity')
        digest = hashlib.sha256(identity.read_bytes()).hexdigest()
        self.config = dict(stage.RELEASE, identity_sha256=digest, vault='oprail-mainnet-keys', node='mainnet-observer-1', secret='observer-01-bls-passphrase', secret_version='a'*32)
        self.release = dict(self.config, config_sha256={})
        for name in ('bls.kw', 'primary.seed', 'worker.seed'):
            key = self.paths('/var/lib/telcoin/node-keys/' + name)
            key.parent.mkdir(exist_ok=True)
            key.write_bytes(b'encrypted-or-test-key')
        self.write_configs()
        self.paths('/etc/telcoin/mainnet-activation-approved').write_text('{}')

    def write_configs(self):
        for name, value in [('/etc/telcoin/mainnet-runtime.json', self.config), ('/etc/telcoin/mainnet-releases/v1.0.0/release.json', self.release)]:
            path = self.paths(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(value))

    def test_missing_key_refuses_before_retrieving_secret_or_starting_container(self):
        self.paths('/var/lib/telcoin/node-keys/bls.kw').unlink()
        with patch.object(launcher.os.path, 'ismount', return_value=True), patch.object(launcher, 'read_json') as read, patch.object(launcher.subprocess, 'Popen') as process:
            with self.assertRaisesRegex(AssertionError, 'Existing identity missing'): launcher.main()
            read.assert_not_called()
            process.assert_not_called()

    def test_missing_authorization_blocks_even_direct_launcher_execution(self):
        self.paths('/etc/telcoin/mainnet-activation-approved').unlink()
        with patch.object(launcher, 'read_json') as read, patch.object(launcher.subprocess, 'Popen') as process:
            with self.assertRaisesRegex(AssertionError, 'Activation not authorized'): launcher.main()
            read.assert_not_called()
            process.assert_not_called()

    def test_missing_mount_refuses_before_secret_retrieval(self):
        with patch.object(launcher.os.path, 'ismount', return_value=False), patch.object(launcher, 'read_json') as read:
            with self.assertRaisesRegex(AssertionError, 'Required mount missing'): launcher.main()
            read.assert_not_called()

    def test_wrong_image_chain_or_identity_cannot_start(self):
        for field, value in [('chain_id', 2017), ('image', 'unapproved:latest'), ('identity_sha256', 'f'*64)]:
            with self.subTest(field=field):
                original = self.config[field]
                self.config[field] = value
                self.write_configs()
                with patch.object(launcher, 'read_json') as read:
                    with self.assertRaises(AssertionError): launcher.main()
                    read.assert_not_called()
                self.config[field] = original

    def test_secret_uses_pinned_version_and_stdin_only_with_readonly_existing_keys(self):
        process = Mock()
        process.wait.return_value = 0
        with patch.object(launcher.os.path, 'ismount', return_value=True), patch.object(launcher, 'read_json', side_effect=[{'access_token': 'token'}, {'value': 'disposable-test-passphrase'}]) as read, patch.object(launcher.subprocess, 'Popen', return_value=process) as popen:
            self.assertEqual(launcher.main(), 0)
        self.assertIn('/'+'a'*32+'?api-version=', read.call_args.args[0])
        command = popen.call_args.args[0]
        self.assertNotIn('disposable-test-passphrase', ' '.join(command))
        self.assertNotIn('env', popen.call_args.kwargs)
        self.assertIn('type=bind,src=/var/lib/telcoin/node-keys,dst=/var/lib/telcoin/node-keys,readonly', command)
        self.assertIn('stdin', command)
        self.assertNotIn('keytool', command)
        self.assertIn('PRIMARY_LISTENER_MULTIADDR=/ip4/0.0.0.0/udp/49590/quic-v1', command)
        self.assertIn('WORKER_LISTENER_MULTIADDR=/ip4/0.0.0.0/udp/49594/quic-v1', command)
        process.stdin.write.assert_called_once_with(b'disposable-test-passphrase\n')

    def test_activation_defaults_to_no_changes(self):
        with patch.object(sys, 'argv', ['activate', '--node', 'mainnet-observer-1', '--reference-rpc', 'https://reference.example']), patch.object(activate, 'sample_reference') as rpc, patch.object(activate.readiness, 'az') as azure, patch('builtins.print'):
            activate.main()
            rpc.assert_not_called()
            azure.assert_not_called()

    def test_adiri_reference_blocks_activation_before_guest_mutation(self):
        with patch.object(sys, 'argv', ['activate', '--node', 'mainnet-observer-1', '--reference-rpc', 'https://reference.example', '--apply']), patch.object(activate, 'sample_reference', return_value={'chain_id':2017}), patch.object(activate.readiness, 'az') as azure:
            with self.assertRaisesRegex(ValueError, 'not mainnet'): activate.main()
            azure.assert_not_called()

    def test_reference_preflight_executes_on_selected_observer_and_propagates_firewall_errors(self):
        expected={'error_type':'HTTPError','http_status':403}
        result={'value':[{'message':'[stdout]\n'+json.dumps(expected)+'\n[stderr]\n'}]}
        with patch.object(activate.readiness,'az',return_value=result) as azure:
            self.assertEqual(activate.sample_reference('mainnet-observer-2','https://rpc.telcoin.network'),expected)
        args=azure.call_args.args
        self.assertEqual(args[:3],('vm','run-command','invoke'))
        self.assertEqual(args[args.index('-n')+1],'mainnet-observer-2')
        script=args[args.index('--scripts')+1]
        self.assertIn('eth_blockNumber',script)
        self.assertNotIn('systemctl',script)
        compile(script.split("<<'REFERENCE'\n",1)[1].rsplit('\nREFERENCE',1)[0],'<guest>','exec')

    def test_reference_error_blocks_authorization_and_activation(self):
        with patch.object(sys,'argv',['activate','--node','mainnet-observer-1','--reference-rpc','https://reference.example','--apply']),patch.object(activate,'sample_reference',return_value={'error_type':'HTTPError','http_status':403}),patch.object(activate.readiness,'az') as azure:
            with self.assertRaisesRegex(ValueError,'cannot query reference'):activate.main()
            azure.assert_not_called()

    def test_mainnet_rate_pause_is_reversible_and_does_not_change_adiri_template(self):
        paused=public.render_proxy('10.54.0.11')
        self.assertNotIn('limit_req ',paused)
        self.assertNotIn('limit_req_zone ',paused)
        self.assertIn('TEMPORARY 2026-12-02',paused)
        self.assertIn('client_max_body_size 1m;',paused)
        self.assertIn('proxy_read_timeout 60s;',paused)
        restored=public.render_proxy('10.54.0.11',True)
        self.assertIn('rate=30r/s;',restored)
        self.assertIn('rate=200r/s;',restored)
        self.assertIn('burst=60 nodelay;',restored)
        self.assertIn('burst=400 nodelay;',restored)
        self.assertIn('limit_req zone=rpc_client',(public.ROOT/'infra/rpc-tls/nginx-public.conf.in').read_text())

    def test_guest_programs_compile_and_dormant_unit_has_independent_gate(self):
        for module, marker, replacements in [(stage, 'STAGE', {'__RELEASE__':repr(stage.RELEASE), '__SIGNERS__':repr(stage.SIGNERS), '__FINGERPRINT__':repr('a'*64)}), (prepare, 'PREPARE', {'__PAYLOAD__':repr({'config':{}})}), (public, 'PUBLIC', {'__PAYLOAD__':repr({})})]:
            source = module.GUEST
            for key, value in replacements.items(): source = source.replace(key, value)
            compile(source.split("<<'"+marker+"'\n", 1)[1].rsplit('\n'+marker, 1)[0], '<guest>', 'exec')
        self.assertIn('ConditionPathExists=/etc/telcoin/mainnet-activation-approved', prepare.UNIT)
        script=public.RELOAD_GUEST.replace('__CONTENT__',repr('cHVibGlj')).replace('__FINGERPRINT__',repr('a'*64))
        compile(script.split("<<'RELOAD'\n",1)[1].rsplit('\nRELOAD',1)[0],'<reload-guest>','exec')

    def test_nginx_validation_uses_host_addresses_before_starting_proxy(self):
        script = public.proxy_start_script()
        commands = script.splitlines()
        address = next(i for i, line in enumerate(commands) if 'ip address replace' in line)
        validate = next(i for i, line in enumerate(commands) if 'docker run' in line)
        start = next(i for i, line in enumerate(commands) if 'systemctl enable --now' in line)
        self.assertLess(address, validate)
        self.assertLess(validate, start)
        self.assertIn(public.FRONTEND+'/32 dev lo', commands[address])
        self.assertIn('--network host', commands[validate])
        self.assertNotIn('--network none', commands[validate])
        self.assertIn('telcoin-rpc-tls.service', commands[start])
        self.assertNotIn('telcoin-observer', commands[start])


if __name__ == '__main__': unittest.main()
