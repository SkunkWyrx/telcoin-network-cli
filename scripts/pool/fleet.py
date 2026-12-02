#!/usr/bin/env python3
"""Explicit, serialized observer operations. Defaults to plan-only; mutations require --apply."""
import argparse
import contextlib
from datetime import datetime, timezone
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
import time
import uuid

from policy import complete_pairs, pinned_image, retention, upgrade_order

ROOT = Path(__file__).resolve().parents[2]


def execute(argv, capture=True, stdin=None, env=None):
    return subprocess.run(argv, input=stdin, text=True, check=True,
                          stdout=subprocess.PIPE if capture else None, env=env).stdout


class Fleet:
    def __init__(self, config, apply=False):
        self.c, self.apply = config, apply
        if config['network'] not in ('adiri', 'mainnet'):
            raise ValueError('Unsupported network')
        int(str(config['chain_id']), 0)
        upgrade_order(config['nodes'])
        self.config_path = None
        self.state = Path(os.getenv('OBSERVER_STATE_DIR', str(ROOT / '.observer-state'))) / config['network'] / config['pool']
        self.state.mkdir(parents=True, exist_ok=True, mode=0o700)
        issuer = self.state / 'issuer.json'
        if issuer.exists() and self.c.get('public_rpc'):
            self.c['public_rpc']['issuer'] = json.loads(issuer.read_text())['issuer']
        inventory = self.state / 'nodes.json'
        if inventory.exists():
            self.c['nodes'] = json.loads(inventory.read_text())['nodes']
            upgrade_order(self.c['nodes'])

    def az(self, *args):
        return json.loads(execute(['az', *args, '--subscription', self.c['subscription'], '-o', 'json']) or 'null')

    def ssh(self, node, script):
        if not re.fullmatch(r'[A-Za-z0-9.-]+', node['host']):
            raise ValueError('Invalid SSH hostname')
        return execute(['ssh', '-i', str(Path(self.c['ssh_key']).expanduser()),
                        '-o', 'IgnoreUnknown=UseKeychain', '-o', 'UseKeychain=yes',
                        '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15',
                        self.c.get('ssh_user', 'azureuser') + '@' + node['host'],
                        'sudo bash -se'], stdin=script)

    def save(self, name, data):
        path = self.state / name
        with tempfile.NamedTemporaryFile('w', dir=self.state, delete=False) as output:
            os.chmod(output.name, 0o600)
            json.dump(data, output, indent=2)
            output.flush()
            os.fsync(output.fileno())
        Path(output.name).replace(path)

    def vm(self, node):
        vm = self.az('vm', 'show', '-g', self.c['resource_group'], '-n', node['name'])
        if (vm.get('tags') or {}).get('telcoin-chain') != self.c['network']:
            raise ValueError('Refusing VM with wrong/missing network tag')
        return vm

    def synced(self, node):
        try:
            body = self.ssh(node, "curl -s --max-time 10 http://127.0.0.1:9090/status\n")
            return json.loads(body).get('ready') is True
        except (subprocess.CalledProcessError, ValueError):
            return False

    def wait_synced(self, node):
        deadline = time.monotonic() + self.c.get('upgrade_timeout_seconds', 7200)
        successes = 0
        while time.monotonic() < deadline:
            successes = successes + 1 if self.synced(node) else 0
            if successes >= self.c.get('ready_samples', 3):
                return
            time.sleep(self.c.get('poll_seconds', 10))
        raise RuntimeError('Sync gate timed out for ' + node['name'] + '; no later node will be changed')

    def install_health(self, node):
        print('Install readiness (no VM start):', node['name'])
        if not self.apply:
            return
        self.vm(node)
        if self.c['network']=='mainnet' or self.c.get('readiness_mode')=='native-consensus':
            from native_health import settings
            policy=json.loads((ROOT/('infra/pool/'+self.c['network']+'-native-health.json')).read_text())
            peers={}
            for peer in self.c['nodes']:
                nic=self.az('network','nic','show','-g',self.c['resource_group'],'-n',peer['name']+'-nic')
                peers[peer['name']]='http://'+nic['ipConfigurations'][0]['privateIPAddress']+':9090/status'
            if policy['coordinator'] not in peers:policy['coordinator']=sorted(peers)[0]
            config=settings(policy,node['name'],peers)
            source='native_health.py';unit='native-readiness.service'
        else:
            config={key:self.c[key] for key in ('reference_rpc','chain_id','max_lag','poll_seconds','health_ttl_seconds')}
            source='health.py';unit='readiness.service'
        commands=['install -d -m 755 /usr/local/lib/telcoin', 'install -d -m 700 /etc/telcoin']
        for path, content, mode in [
            ('/usr/local/lib/telcoin/'+source,(ROOT/'scripts/pool'/source).read_text(),'755'),
            ('/etc/telcoin/readiness.json',json.dumps(config),'600'),
            ('/etc/systemd/system/telcoin-readiness.service',(ROOT/'infra/pool'/unit).read_text(),'644'),
        ]:
            # Shell-quote the contents; never interpolate settings as executable shell text.
            commands.append('printf %s ' + shlex.quote(content) + ' > ' + shlex.quote(path) +
                            '\nchmod ' + mode + ' ' + shlex.quote(path))
        commands += ['systemctl daemon-reload','systemctl enable telcoin-readiness','systemctl restart telcoin-readiness']
        self.ssh(node,'\n'.join(commands)+'\n')

    def build(self, ref):
        if not re.fullmatch(r'[A-Za-z0-9._/-]+', ref):
            raise ValueError('Invalid release ref')
        if self.c['network'] == 'mainnet' and ref.startswith('refs/tags/') and 'adiri' in ref:
            raise ValueError('Mainnet requires a mainnet release tag')
        # A separate network repository and immutable unique tag prevent cross-network latest.
        if self.c['network'] == 'mainnet' and 'adiri' in self.c['features'].split(','):
            raise ValueError('Mainnet must not compile the adiri feature')
        if self.c['network'] == 'adiri' and 'adiri' not in self.c['features'].split(','):
            raise ValueError('Adiri requires its build feature')
        tag = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:8]
        print('Build', self.c['network'], ref, 'as', self.c['repository'] + ':' + tag)
        if not self.apply:
            return
        sha = execute(['git', 'ls-remote', self.c['git_repository'], ref, ref + '^{}']).splitlines()
        if not sha:
            raise ValueError('Release ref not found; use a full refs/tags/... or refs/heads/... ref')
        commit = next((s.split()[0] for s in sha if s.endswith('^{}')), sha[0].split()[0])
        with tempfile.TemporaryDirectory() as directory:
            context = Path(directory)
            (context / 'src/docker').mkdir(parents=True)
            for name in ('Dockerfile', 'entrypoint.sh'):
                (context / 'src/docker' / name).write_bytes((ROOT / 'src/docker' / name).read_bytes())
            self.az('acr', 'build', '--registry', self.c['registry'], '-g', self.c['registry_resource_group'],
                    '--no-logs', '--platform', 'linux/amd64', '--image', self.c['repository'] + ':' + tag,
                    '--build-arg', 'GIT_TAG=', '--build-arg', 'GIT_BRANCH=' + commit,
                    '--build-arg', 'GIT_REPO_URL=' + self.c['git_repository'],
                    '--build-arg', 'NETWORK_FEATURES=' + self.c['features'],
                    '--file', 'src/docker/Dockerfile', str(context))
        manifest = self.az('acr', 'repository', 'show', '--name', self.c['registry'],
                           '--image', self.c['repository'] + ':' + tag)
        image = pinned_image(self.c['registry'] + '.azurecr.io/' + self.c['repository'] + '@' + manifest['digest'])
        # Build success is not promotion: an operator must validate before latest.json changes.
        release = {'network': self.c['network'], 'ref': ref, 'commit': commit, 'image': image,
                   'tag': tag, 'built_at': datetime.now(timezone.utc).isoformat(), 'validated': False}
        self.save('candidate.json', release)
        print('Candidate saved. Validate it, then explicitly promote its digest; no running nodes changed.')

    def promote(self, image):
        image = pinned_image(image)
        candidate = json.loads((self.state / 'candidate.json').read_text())
        if candidate['image'] != image or candidate['network'] != self.c['network']:
            raise ValueError('Digest does not match this network candidate')
        print('Explicit validation/promotion of', image)
        if self.apply:
            candidate['validated'] = True
            self.save('latest-release.json', candidate)

    def upgrade(self, image, recovery=False):
        image = pinned_image(image)
        expected = self.c['registry'] + '.azurecr.io/' + self.c['repository'] + '@'
        if not image.startswith(expected):
            raise ValueError('Image is outside this network release repository')
        nodes = upgrade_order(self.c['nodes'])
        if len(nodes) < 2 and not self.c.get('allow_single_node_maintenance', False):
            raise ValueError('At least two nodes required; opt into single-node downtime explicitly')
        print('Sequential upgrade order:', ', '.join(n['name'] for n in nodes))
        if not self.apply:
            return
        if not recovery and not all(self.synced(node) for node in nodes):
            raise RuntimeError('All nodes must pass readiness before rolling upgrade begins')
        completed = []
        for node in nodes:
            if recovery and any(not self.synced(previous) for previous in completed):
                raise RuntimeError('Previously recovered observer is no longer synced; stopping recovery')
            self.vm(node)
            self.ssh(node, '/usr/local/sbin/telcoin-registry-login ' + shlex.quote(self.c['registry'] + '.azurecr.io') + '\n'
                     'docker pull ' + shlex.quote(image) + '\n')
            self.ssh(node, 'install -d /run/telcoin\ntouch /run/telcoin/draining\n')
            time.sleep(self.c.get('drain_seconds', 30))
            self.save('upgrade-progress.json', {'node': node['name'], 'image': image, 'state': 'drained'})
            if recovery:
                self.recovery_backup(node)
            script = ('cp -p /etc/telcoin/image.conf /etc/telcoin/image.conf.before-upgrade\n'
                      'systemctl stop telcoin-observer\n'
                      'python3 - <<\'PY\'\nfrom pathlib import Path\np=Path("/etc/telcoin/image.conf")\n'
                      'lines=[s for s in p.read_text().splitlines() if not s.startswith("IMAGE=")]\n'
                      'p.write_text("\\n".join(lines)+"\\nIMAGE="+' + repr(image) + '+"\\n")\nPY\n'
                      'systemctl start telcoin-observer\n')
            self.ssh(node, script)
            # Exceptions leave this node drained and stop the entire sequence. Never blindly
            # downgrade a binary against a database whose schema may have changed.
            self.wait_synced(node)
            running = self.ssh(node, 'docker inspect telcoin-observer --format "{{.Config.Image}}"\n').strip()
            if running != image:
                raise RuntimeError('Unexpected running image; node remains drained')
            self.ssh(node, 'rm /run/telcoin/draining\n')
            self.save('upgrade-progress.json', {'node': node['name'], 'image': image, 'state': 'ready'})
            print(node['name'], 'synced and returned to service')
            completed.append(node)

    def recovery_backup(self, node):
        """Cold rollback copy of an unsynced node, never a provisioning snapshot."""
        vm = self.vm(node)
        disks = {d['lun']: d['managedDisk']['id'] for d in vm['storageProfile']['dataDisks']}
        if set(disks) != {0, 1}:
            raise ValueError('Recovery requires exactly the execution and consensus disks')
        stamp = datetime.now(timezone.utc)
        capture = 'recovery-' + node['name'] + '-' + stamp.strftime('%Y%m%dT%H%M%SZ')
        created = []
        try:
            self.ssh(node, '''since=$(date -u +%FT%T.%NZ)
id=$(docker inspect telcoin-observer --format '{{.Id}}')
systemctl stop telcoin-observer
test -z "$(docker ps -q --filter "id=$id")"
events=$(docker events --since "$since" --until "$(date -u +%FT%T.%NZ)" --filter "container=$id" --filter event=die --format '{{.Actor.Attributes.exitCode}}')
case "$events" in
  0|143) ;;
  *) echo "Cannot verify graceful observer exit; refusing migration backup" >&2; exit 1 ;;
esac
sync
''')
            self.az('vm', 'deallocate', '-g', self.c['resource_group'], '-n', node['name'])
            for lun, kind in [(0, 'execution'), (1, 'consensus')]:
                snapshot = self.az('snapshot', 'create', '-g', self.c['resource_group'],
                                   '-n', capture + '-' + kind, '--location', self.c['location'],
                                   '--source', disks[lun], '--incremental', 'true', '--tags',
                                   'managed-by=oprail-observer-recovery', 'network=' + self.c['network'],
                                   'node=' + node['name'], 'capture=' + capture, 'disk=' + kind,
                                   'capture-status=pending', 'captured-at=' + stamp.isoformat())
                created.append(snapshot['id'])
            deadline = time.monotonic() + self.c.get('snapshot_copy_timeout_seconds', 14400)
            while time.monotonic() < deadline:
                copies = [self.az('snapshot', 'show', '--ids', resource) for resource in created]
                if all(s.get('completionPercent') == 100 and s.get('provisioningState') == 'Succeeded' for s in copies):
                    break
                time.sleep(30)
            else:
                raise RuntimeError('Recovery backup copies incomplete; migration refused')
            for resource in created:
                self.az('tag', 'update', '--resource-id', resource, '--operation', 'Merge', '--tags', 'capture-status=complete')
            self.save('recovery-backup-' + node['name'] + '.json', {
                'node': node['name'], 'captured_at': stamp.isoformat(),
                'execution': created[0], 'consensus': created[1], 'complete': True,
                'provisioning_eligible': False})
            print('Completed cold recovery backup for', node['name'], flush=True)
        finally:
            # No new binary has run yet. Recover the original service even if the
            # copy failed, but retain its drain marker and propagate the failure.
            self.az('vm', 'start', '-g', self.c['resource_group'], '-n', node['name'])
            for attempt in range(60):
                try:
                    self.ssh(node, 'install -d /run/telcoin\ntouch /run/telcoin/draining\nsystemctl start telcoin-observer\n')
                    break
                except subprocess.CalledProcessError:
                    if attempt == 59:
                        raise
                    time.sleep(5)

    def pairs(self, include_recovery=False):
        snapshots = self.az('snapshot', 'list', '-g', self.c['resource_group'])
        return complete_pairs(snapshots, self.c['network'], self.c['pool'], include_recovery=include_recovery)

    def snapshot(self, source=None, disposable=False):
        nodes = upgrade_order(self.c['nodes'])
        if not nodes:
            raise ValueError('No nodes configured')
        node = next((n for n in nodes if n['name'] == source), None) if source else nodes[0]
        if node is None:
            raise ValueError('Unknown snapshot source: ' + source)
        print('Capture paired data disks from:', node['name'])
        if not self.apply:
            return
        vm = self.vm(node)
        instance = self.az('vm', 'get-instance-view', '-g', self.c['resource_group'], '-n', node['name'])
        running = any(s['code'] == 'PowerState/running' for s in instance['instanceView']['statuses'])
        if disposable and (not re.fullmatch(r'adiri-observer-backup-[a-f0-9]{8}', node['name']) or (vm.get('tags') or {}).get('purpose') != 'temporary-backup-observer'):
            raise ValueError('Only a tagged disposable helper may remain deallocated during snapshot copy')
        if not running:
            raise ValueError('Scheduled capture requires a running, healthy source; never starts a stopped node')
        if not self.synced(node):
            raise RuntimeError('Snapshot source is not synced')
        others = [n for n in nodes if n['name'] != node['name']]
        allow_single = self.c.get('allow_single_node_maintenance', False) and self.c['network'] != 'mainnet'
        if not any(self.snapshot_keeper_ready(n) for n in others) and not allow_single:
            raise RuntimeError('No second ready observer; snapshot downtime needs explicit opt-in')
        disks = {d['lun']: d['managedDisk']['id'] for d in vm['storageProfile']['dataDisks']}
        if set(disks) != {0, 1}:
            raise ValueError('Expected exactly the execution and consensus data disks')
        stamp = datetime.now(timezone.utc)
        capture = self.c['pool'] + '-' + stamp.strftime('%Y%m%dT%H%M%SZ') + '-' + uuid.uuid4().hex[:6]
        created = []
        self.ssh(node, 'install -d /run/telcoin\n(set -o noclobber; printf %s snapshot > /run/telcoin/draining)\n')
        stop_attempted = False
        try:
            time.sleep(self.c.get('drain_seconds', 30))
            if not any(self.snapshot_keeper_ready(n) for n in others) and not allow_single:
                raise RuntimeError('No second ready observer after drain; snapshot source kept running')
            stop_attempted = True
            self.ssh(node, '''since=$(date -u +%FT%T.%NZ)
id=$(docker inspect telcoin-observer --format '{{.Id}}')
systemctl stop telcoin-observer
test -z "$(docker ps -q --filter "id=$id")"
events=$(docker events --since "$since" --until "$(date -u +%FT%T.%NZ)" --filter "container=$id" --filter event=die --format '{{.Actor.Attributes.exitCode}}')
case "$events" in
  0|143) ;;
  *) echo "Could not verify graceful observer exit (Docker exit: $events)" >&2; exit 1 ;;
esac
sync
''')
            self.az('vm', 'deallocate', '-g', self.c['resource_group'], '-n', node['name'])
            for lun, kind in [(0, 'execution'), (1, 'consensus')]:
                tags = ['managed-by=oprail-observer-fleet', 'network=' + self.c['network'],
                        'pool=' + self.c['pool'], 'capture=' + capture, 'disk=' + kind,
                        'capture-status=pending', 'captured-at=' + stamp.isoformat(), 'source-node=' + node['name']]
                snapshot = self.az('snapshot', 'create', '-g', self.c['resource_group'],
                                   '-n', capture + '-' + kind, '--location', self.c['location'],
                                   '--source', disks[lun], '--incremental', 'true', '--tags', *tags)
                created.append(snapshot['id'])
        finally:
            if not stop_attempted:
                self.ssh(node, 'rm -f /run/telcoin/draining\n')
            elif not disposable:
                self.restart_snapshot_source(node)
        deadline = time.monotonic() + self.c.get('snapshot_copy_timeout_seconds', 14400)
        while time.monotonic() < deadline:
            copies = [self.az('snapshot', 'show', '--ids', resource) for resource in created]
            if all(s.get('completionPercent') == 100 and s.get('provisioningState') == 'Succeeded' for s in copies):
                break
            time.sleep(30)
        else:
            raise RuntimeError('Copies not complete; partial capture retained, latest unchanged')
        if disposable:
            self.restart_snapshot_source(node)
        for resource in created:
            self.az('tag', 'update', '--resource-id', resource, '--operation', 'Merge',
                    '--tags', 'capture-status=complete')
        pairs = self.pairs()
        self.save('latest-snapshot.json', self.serial_pair(pairs[-1]))
        print('Latest validated pair:', capture)

    def snapshot_keeper_ready(self, node):
        if not self.synced(node):
            return False
        if self.c['network'] != 'mainnet':
            return True
        # /status ignores drain markers for recovery controllers; /readyz does not.
        command = ''
        if self.c.get('public_rpc'):
            command = 'systemctl is-active --quiet telcoin-rpc-tls.service\n'
        command += 'curl -fsS --max-time 5 http://127.0.0.1:9090/readyz\n'
        try:
            status = json.loads(self.ssh(node, command))
            return isinstance(status, dict) and status.get('ready') is True
        except (subprocess.CalledProcessError, ValueError, TypeError):
            return False

    def restart_snapshot_source(self, node):
        self.az('vm', 'start', '-g', self.c['resource_group'], '-n', node['name'])
        for attempt in range(60):
            try:
                self.ssh(node, 'systemctl start telcoin-observer\n')
                break
            except subprocess.CalledProcessError:
                if attempt == 59: raise
                time.sleep(5)
        self.wait_synced(node)
        self.ssh(node, 'rm -f /run/telcoin/draining\n')

    @staticmethod
    def serial_pair(pair):
        return {**pair, 'created': pair['created'].isoformat()}

    def prune(self):
        now = datetime.now(timezone.utc)
        current = self.pairs()
        if not current or (now - current[-1]['created']).total_seconds() > self.c.get('backup_max_age_hours', 24) * 3600:
            raise ValueError('Keep existing recovery points until a current completed backup is verified')
        keep, delete = retention(self.pairs(include_recovery=self.c.get('prune_recovery_snapshots', False)), now,
                                 self.c.get('snapshot_retention_days', 7))
        print(json.dumps({'keep': [p['capture'] for p in keep], 'delete': [p['capture'] for p in delete]}, indent=2))
        if self.apply:
            path = self.state / 'prune.json'
            previous = json.loads(path.read_text()) if path.exists() else {}
            pending = previous.get('remaining', [])
            pending = list(dict.fromkeys(pending + [p[k] for p in delete for k in ('execution','consensus')]))
            self.save('prune.json', {'remaining': pending})
            present = {s['id'].lower(): s for s in self.az('snapshot','list','-g',self.c['resource_group'])}
            for identifier in list(pending):
                if identifier.lower() in present:
                    tags = present[identifier.lower()].get('tags') or {}
                    owners = ['oprail-observer-fleet'] + (['oprail-observer-recovery'] if self.c.get('prune_recovery_snapshots') else [])
                    if tags.get('managed-by') not in owners or tags.get('network') != self.c['network'] or (tags.get('managed-by') == 'oprail-observer-fleet' and tags.get('pool') != self.c['pool']):
                        raise ValueError('Snapshot deletion ownership changed; inspect before retry')
                    if identifier in {p[k] for p in keep for k in ('execution','consensus')}:
                        raise ValueError('Refusing deletion of a retained recovery point')
                    self.az('snapshot','delete','--ids',identifier)
                pending.remove(identifier)
                self.save('prune.json', {'remaining': pending})

    def add(self, env_file, candidate_image=None, fresh=False, seed_pair=None, serve_public=True, temporary_backup=False):
        if candidate_image:
            image = pinned_image(candidate_image)
            expected = self.c['registry'] + '.azurecr.io/' + self.c['repository'] + '@'
            if not image.startswith(expected):
                raise ValueError('Candidate image is outside the network release repository')
            print('Use an explicit candidate for this new node only:', image)
        print('Provision with fresh disks using' if fresh else 'Provision from latest completed snapshot pair using', env_file)
        if self.c.get('public_rpc'):
            print('Public HTTPS membership requires private sync and a verified TLS proxy.')
        if not self.apply:
            return
        if fresh and seed_pair: raise ValueError('Cannot combine a fresh database with seed disks')
        if seed_pair:
            prefix = f"/subscriptions/{self.c['subscription']}/resourceGroups/{self.c['resource_group']}/providers/Microsoft.Compute/snapshots/"
            if any(not seed_pair[k].lower().startswith(prefix.lower()) for k in ('execution','consensus')):
                raise ValueError('Backup seed snapshots must be in this observer resource group')
        pairs = [seed_pair] if seed_pair else ([] if fresh else self.pairs())
        if not fresh and not pairs:
            raise ValueError('No completed owned snapshot pair; refuse genesis fallback')
        if not candidate_image:
            release = json.loads((self.state / 'latest-release.json').read_text())
            if release.get('network') != self.c['network'] or not release.get('validated'):
                raise ValueError('No promoted release for this network')
            image = pinned_image(release['image'])
        if not image.startswith(self.c['registry'] + '.azurecr.io/'):
            raise ValueError('Promoted release uses a different registry')
        pair = {} if fresh else pairs[-1]
        env = dict(os.environ, ENV_FILE=str(Path(env_file).resolve()),
                   AZURE_SUBSCRIPTION_ID=self.c['subscription'], AZURE_RESOURCE_GROUP=self.c['resource_group'],
                   ACR_NAME=self.c['registry'], ACR_RESOURCE_GROUP=self.c['registry_resource_group'],
                   CHAIN=self.c['network'], EXPECTED_CHAIN_ID=str(self.c['chain_id']), NETWORK_RPC_URL='' if self.c['network']=='mainnet' or self.c.get('readiness_mode')=='native-consensus' else self.c['reference_rpc'],
                   SKIP_IMAGE_BUILD='true', IMAGE_REPO=image.split('.azurecr.io/', 1)[1].split('@')[0], IMAGE_DIGEST=image.split('@')[1],
                   EXECUTION_SNAPSHOT_ID=pair.get('execution', ''), CONSENSUS_SNAPSHOT_ID=pair.get('consensus', ''),
                   EXISTING_SUBNET_ID=self.subnet_id(), BACKEND_POOL_ID=self.backend_id(),
                   PRIVATE_RPC_SOURCE_CIDRS=self.c.get('private_rpc_source_cidrs', self.c.get('api_cidr', '10.51.0.0/16')), PUBLIC_RPC_ENABLED='false')
        storage = self.c.get('storage', {})
        # Pool sizing wins over a legacy node template or inherited shell settings.
        if self.c.get('compute', {}).get('vm_size'):
            env['VM_SIZE'] = self.c['compute']['vm_size']
        if 'iops' in storage:
            env['DATA_DISK_IOPS'] = str(storage['iops'])
        for key, env_key in [('execution_size_gb', 'EXECUTION_DISK_SIZE_GB'), ('consensus_size_gb', 'CONSENSUS_DISK_SIZE_GB')]:
            size = storage.get(key, 512)
            if not fresh:
                kind = 'execution' if key.startswith('execution') else 'consensus'
                source = self.az('snapshot', 'show', '--ids', pair[kind])
                restored_size = int(source.get('diskSizeGB', source.get('diskSizeGb')))
                if restored_size > size:
                    print(f'{kind} snapshot requires {restored_size} GiB; the configured {size} GiB floor cannot shrink a restore.')
                size = max(size, restored_size)
            env[env_key] = str(size)
        env['DISK_AUTO_GROW_ENABLED'] = str(storage.get('auto_grow', False)).lower()
        env['DISK_GROW_THRESHOLD_PERCENT'] = str(storage.get('threshold_percent', 75))
        env['DISK_GROW_INCREMENT_GB'] = str(storage.get('increment_gb', 50))
        env['AZURE_LOCATION'] = self.c['location']
        settings = json.loads(execute(['bash', '-c',
            'set -a; source "$1"; python3 -c ' + shlex.quote(
                'import json,os; print(json.dumps({k:os.environ.get(k) for k in ["VM_NAME","VM_DNS_LABEL"]}))'),
            'node-settings', str(Path(env_file).resolve())], env=env))
        if not settings.get('VM_NAME') or not settings.get('VM_DNS_LABEL'):
            raise ValueError('Node settings require VM_NAME and VM_DNS_LABEL')
        if any(n['name'] == settings['VM_NAME'] for n in self.c['nodes']):
            raise ValueError('Node name already belongs to this pool')
        if temporary_backup and (self.c['network'] != 'adiri' or serve_public or not re.fullmatch(r'adiri-observer-backup-[a-f0-9]{8}', settings['VM_NAME'])):
            raise ValueError('Invalid temporary backup observer')
        env.update(settings)
        execute(['bash', str(ROOT / 'scripts/deploy-azure-vm.sh')], capture=False, env=env)
        node = {'name': settings['VM_NAME'],
                'host': settings['VM_DNS_LABEL'] + '.' + self.c['location'] + '.cloudapp.azure.com',
                'ordinal': max([n['ordinal'] for n in self.c['nodes']] or [0]) + 1}
        self.c['nodes'].append(node)
        self.save_profile()
        if temporary_backup:
            self.az('tag','update','--resource-id',self.vm(node)['id'],'--operation','Merge','--tags','purpose=temporary-backup-observer')
        # Native peer graphs are refreshed before the strict sync gate; no node process is restarted.
        if self.c['network']=='mainnet' or self.c.get('readiness_mode')=='native-consensus':
            for peer in self.c['nodes']:self.install_health(peer)
        # Persist provisioned nodes before the potentially long sync wait.
        self.wait_synced(node)
        print('Node synced and added to the pool profile:', node['name'])
        if serve_public and self.c.get('public_rpc'):
            self.install_public_rpc(node)

    def install_public_rpc(self, node):
        config = self.c.get('public_rpc')
        if not config:
            raise ValueError('No public RPC configuration for this pool')
        if node['name'] == config['issuer']:
            raise ValueError('Refusing to reconfigure the certificate issuer as a follower')
        hostnames = [config['hostname'], *config.get('aliases', [])]
        if any(not re.fullmatch(r'[a-z0-9.-]+', name) for name in hostnames):
            raise ValueError('Invalid public hostname')
        print('Set up public HTTPS after private sync:', node['name'])
        if not self.apply:
            return
        vm = self.vm(node)
        if not self.synced(node):
            raise ValueError('Observer must be synced before public HTTPS setup')
        rg = self.c['resource_group']
        if len(vm['networkProfile']['networkInterfaces']) != 1:
            raise ValueError('Expected exactly one observer NIC')
        nic = self.az('network', 'nic', 'show', '--ids', vm['networkProfile']['networkInterfaces'][0]['id'])
        nsg = nic['networkSecurityGroup']['id'].rsplit('/', 1)[-1]
        if nsg != node['name'] + '-nsg':
            raise ValueError('Refusing to edit a shared or unexpected NSG')
        ipconfig = next(ip for ip in nic['ipConfigurations'] if ip['name'] == 'primary')
        if self.backend_id().lower() not in [p['id'].lower() for p in ipconfig.get('loadBalancerBackendAddressPools', [])]:
            raise ValueError('Observer is missing its private pool membership')
        backend = str(ipaddress.IPv4Address(ipconfig['privateIPAddress']))
        frontend = str(ipaddress.IPv4Address(config['frontend']))
        public_ip = self.az('network', 'public-ip', 'show', '-g', rg, '-n', config['public_ip_name'])
        if public_ip['ipAddress'] != frontend:
            raise ValueError('Public IP does not match pool configuration')
        lb = self.az('network', 'lb', 'show', '-g', rg, '-n', config['load_balancer'])
        if not any((f.get('publicIPAddress') or {}).get('id', '').lower() == public_ip['id'].lower()
                   for f in lb['frontendIPConfigurations']):
            raise ValueError('Public IP is not attached to the configured load balancer')
        image = pinned_image(config['proxy_image'])
        vault = self.az('keyvault', 'show', '-g', rg, '-n', config['vault'])
        self.az('role', 'assignment', 'create', '--assignee-object-id', vm['identity']['principalId'],
                '--assignee-principal-type', 'ServicePrincipal', '--role', 'Key Vault Secrets User',
                '--scope', vault['id'] + '/secrets/' + config['secret'])
        files = ROOT / 'infra/rpc-tls'
        replacements = {'@FRONTEND_IP@': frontend, '@BACKEND_IP@': backend,
                        '@HOSTNAME@': ' '.join(hostnames), '@IMAGE@': image}
        commands = ['install -d -m 0700 /etc/telcoin/rpc-tls']
        for source, destination in (
            ('nginx-public.conf.in', '/etc/telcoin/rpc-tls/nginx.conf'),
            ('telcoin-rpc-tls.service.in', '/etc/systemd/system/telcoin-rpc-tls.service'),
            ('cert-sync.py', '/etc/telcoin/cert-sync.py'),
            ('oprail-rpc-cert-sync.service', '/etc/systemd/system/oprail-rpc-cert-sync.service'),
            ('oprail-rpc-cert-sync.timer', '/etc/systemd/system/oprail-rpc-cert-sync.timer'),
        ):
            content = (files / source).read_text()
            for tag, value in replacements.items():
                content = content.replace(tag, value)
            commands.append(f'printf %s {shlex.quote(content)} > {shlex.quote(destination)}')
        bundle = json.dumps({k: config[k] for k in ('vault', 'secret', 'hostname', 'frontend')})
        commands.extend([
            'umask 077; printf %s ' + shlex.quote(bundle) + ' > /etc/telcoin/cert-sync.json',
            'docker pull ' + shlex.quote(image),
            'for attempt in $(seq 1 24); do if python3 /etc/telcoin/cert-sync.py pull; then break; fi; '
            'if [ "$attempt" = 24 ]; then exit 1; fi; sleep 10; done',
            'systemctl daemon-reload',
            'systemctl enable --now telcoin-rpc-tls oprail-rpc-cert-sync.timer',
            'for attempt in $(seq 1 10); do if curl -fsS --max-time 4 http://' + backend + ':19091/readyz; '
            'then break; fi; if [ "$attempt" = 10 ]; then exit 1; fi; sleep 2; done',
            'timeout 8 openssl s_client -connect ' + frontend + ':443 -servername ' + config['hostname']
            + ' -verify_hostname ' + config['hostname'] + ' -verify_return_error </dev/null >/dev/null',
        ])
        self.ssh(node, '\n'.join(commands) + '\n')
        if config.get('api_keys'):
            self.configure_api_keys(node)
        for name, priority, source, address, port in (
            ('Observer-Public-HTTPS', '118', 'Internet', frontend + '/32', '443'),
            ('Observer-Public-Proxy-Probe', '119', 'AzureLoadBalancer', backend + '/32', '19091'),
        ):
            self.az('network', 'nsg', 'rule', 'create', '-g', rg, '--nsg-name', nsg, '-n', name,
                    '--priority', priority, '--direction', 'Inbound', '--access', 'Allow', '--protocol', 'Tcp',
                    '--source-address-prefixes', source, '--source-port-ranges', '*',
                    '--destination-address-prefixes', address, '--destination-port-ranges', port)
        self.az('network', 'nic', 'ip-config', 'address-pool', 'add', '-g', rg, '--nic-name', nic['name'],
                '--ip-config-name', ipconfig['name'], '--lb-name', config['load_balancer'], '--address-pool', 'observers')
        print('Added verified HTTPS proxy to public backend pool:', node['name'])

    def configure_api_keys(self, node):
        """Update only proxy policy; never restart an observer or copy its databases."""
        import importlib.util
        config = self.c['public_rpc']
        keys = config['api_keys']
        spec = importlib.util.spec_from_file_location('rpc_key_sync', ROOT / 'infra/rpc-tls/api-key-sync.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        limits = module.policy(keys)
        if any(not re.fullmatch(r'[a-z0-9.-]+', name) for name in [config['hostname'], *config.get('aliases', [])]):
            raise ValueError('Invalid public hostname')
        if not re.fullmatch(r'[a-z0-9-]{3,24}', keys['vault']):
            raise ValueError('Invalid API key vault')
        if not self.apply:
            print('Configure RPC API key tiers:', node['name'])
            return
        vm = self.vm(node)
        vault = self.az('keyvault', 'show', '-g', self.c['resource_group'], '-n', keys['vault'])
        if ((vault.get('tags') or {}).get('purpose') != 'oprail-rpc-api-keys' or
                (vault.get('tags') or {}).get('network') != self.c['network']):
            raise ValueError('Unexpected API key vault scope')
        roles = self.az('role', 'assignment', 'list', '--scope', vault['id'], '--fill-principal-name', 'false')
        if not any(r['principalId'] == vm['identity']['principalId'] and
                   r['roleDefinitionName'] == 'Key Vault Secrets User' and r['scope'].lower() == vault['id'].lower() for r in roles):
            self.az('role', 'assignment', 'create', '--assignee-object-id', vm['identity']['principalId'],
                    '--assignee-principal-type', 'ServicePrincipal', '--role', 'Key Vault Secrets User', '--scope', vault['id'])
        nic = self.az('network', 'nic', 'show', '--ids', vm['networkProfile']['networkInterfaces'][0]['id'])
        backend = str(ipaddress.IPv4Address(next(i for i in nic['ipConfigurations'] if i['name'] == 'primary')['privateIPAddress']))
        replacements = {'@FRONTEND_IP@': str(ipaddress.IPv4Address(config['frontend'])),
                        '@BACKEND_IP@': backend, '@HOSTNAME@': ' '.join([config['hostname'], *config.get('aliases', [])])}
        for tier in ('anonymous', 'partner', 'internal', 'backend'):
            replacements['@' + tier.upper() + '_BURST@'] = str(limits[tier]['burst'])
        content = (ROOT / 'infra/rpc-tls/nginx-api-keys.conf.in').read_text()
        for tag, value in replacements.items():
            content = content.replace(tag, value)
        commands = ['umask 077', 'install -d -m 0700 /etc/telcoin/rpc-tls']
        for source, destination in [
            ('api-key-sync.py', '/etc/telcoin/api-key-sync.py'),
            ('oprail-rpc-key-sync.service', '/etc/systemd/system/oprail-rpc-key-sync.service'),
            ('oprail-rpc-key-sync.timer', '/etc/systemd/system/oprail-rpc-key-sync.timer')]:
            commands.append('printf %s ' + shlex.quote((ROOT / 'infra/rpc-tls' / source).read_text()) + ' > ' + destination)
        commands += ['printf %s ' + shlex.quote(json.dumps(keys)) + ' > /etc/telcoin/api-keys.json',
                     'for attempt in $(seq 1 24); do if python3 /etc/telcoin/api-key-sync.py; then break; fi; '
                     'if [ "$attempt" = 24 ]; then exit 1; fi; sleep 10; done',
                     'cp -p /etc/telcoin/rpc-tls/nginx.conf /etc/telcoin/rpc-tls/nginx.conf.before-api-keys 2>/dev/null || true',
                     'printf %s ' + shlex.quote(content) + ' > /etc/telcoin/rpc-tls/nginx.conf.next',
                     'mv /etc/telcoin/rpc-tls/nginx.conf.next /etc/telcoin/rpc-tls/nginx.conf',
                     'if systemctl is-active --quiet telcoin-rpc-tls; then '
                     'if ! docker exec telcoin-rpc-tls nginx -t -c /rpc-tls/nginx.conf >/dev/null 2>&1 || ! systemctl reload telcoin-rpc-tls; then '
                     'cp -p /etc/telcoin/rpc-tls/nginx.conf.before-api-keys /etc/telcoin/rpc-tls/nginx.conf.next; '
                     'mv /etc/telcoin/rpc-tls/nginx.conf.next /etc/telcoin/rpc-tls/nginx.conf; '
                     'systemctl reload telcoin-rpc-tls || true; '
                     'echo "Proxy policy validation failed; original configuration restored" >&2; exit 1; fi; '
                     'fi',
                     'systemctl daemon-reload', 'systemctl enable --now oprail-rpc-key-sync.timer']
        self.ssh(node, '\n'.join(commands) + '\n')
        print('RPC API key policy installed:', node['name'])

    def replace_fresh(self, image, template=None):
        from replacement import replace_fresh
        replace_fresh(self, image, template or self.c.get(
            'node_template', '/etc/oprail-observers/' + self.c['network'] + '/template.env'))

    def handoff_issuer(self, old, new):
        """Move Certbot state and narrowly scoped renewal roles before retiring its host."""
        config = self.c['public_rpc']
        if config['issuer'] == new['name']:
            return
        if config['issuer'] != old['name']:
            raise ValueError('Unexpected certificate issuer')
        cert_name = config.get('certificate_name')
        if cert_name and not re.fullmatch(r'[A-Za-z0-9._-]+', cert_name):
            raise ValueError('Invalid renewal certificate name')
        cert_args = ' --cert-name ' + shlex.quote(cert_name) if cert_name else ''
        old_vm, new_vm = self.vm(old), self.vm(new)
        assignments = self.az('role', 'assignment', 'list', '--all', '--fill-principal-name', 'false', '--query',
                              "[?principalId=='" + old_vm['identity']['principalId'] + "']")
        root = ('/subscriptions/' + self.c['subscription'] + '/resourceGroups/' +
                self.c['resource_group'] + '/providers/').lower()
        allowed = {'DNS Zone Contributor', 'Key Vault Secrets Officer'}
        for role in assignments:
            scope = role['scope'].lower()
            if role['roleDefinitionName'] in allowed and (
                    scope.startswith(root + 'microsoft.network/dnszones/_acme-challenge.') or
                    scope == root + 'microsoft.keyvault/vaults/' + config['vault'].lower() or
                    scope == root + 'microsoft.keyvault/vaults/' + config['vault'].lower() +
                    '/secrets/' + config['secret'].lower()):
                self.az('role', 'assignment', 'create', '--assignee-object-id', new_vm['identity']['principalId'],
                        '--assignee-principal-type', 'ServicePrincipal', '--role', role['roleDefinitionName'],
                        '--scope', role['scope'])
        self.ssh(new, 'apt-get update -qq\nDEBIAN_FRONTEND=noninteractive apt-get install -y -qq certbot dnsutils\n')
        # Pause renewal while copying its private state. No archive is logged or written on the runner.
        self.ssh(old, 'systemctl stop oprail-rpc-renew.timer\n'
                 'while [[ $(systemctl show -p ActiveState --value oprail-rpc-renew.service) =~ ^(activating|active|deactivating)$ ]]; do sleep 2; done\n')
        try:
            archive = self.ssh(old, 'set -o pipefail\n'
                               'paths=(var/lib/oprail-acme etc/telcoin/acme '
                               'etc/systemd/system/oprail-rpc-renew.service '
                               'etc/systemd/system/oprail-rpc-renew.timer)\n'
                               'for path in etc/systemd/system/oprail-rpc-renew.{service,timer}.d; do '
                               'if [ -d /"$path" ]; then paths+=("$path"); fi; done\n'
                               'tar -C / -czf - "${paths[@]}" | base64 -w0\n')
            self.ssh(new, 'umask 077\nprintf %s ' + shlex.quote(archive.strip()) +
                     ' | base64 -d | tar -C / -xzf -\n'
                     'systemctl daemon-reload\n'
                     'certbot renew --dry-run --non-interactive --no-random-sleep-on-renew' + cert_args + ' --config-dir /var/lib/oprail-acme/config '
                     '--work-dir /var/lib/oprail-acme/work --logs-dir /var/lib/oprail-acme/logs\n'
                     'python3 /etc/telcoin/cert-sync.py publish\n'
                     'systemctl enable --now oprail-rpc-renew.timer\n')
        except Exception:
            self.ssh(new, 'systemctl disable --now oprail-rpc-renew.timer || true\n')
            self.ssh(old, 'systemctl start oprail-rpc-renew.timer\n')
            raise
        self.save('issuer.json', {'issuer': new['name']})
        config['issuer'] = new['name']

    def save_profile(self):
        # Runtime inventory survives runner checkout cleanup, unlike edits to a tracked profile.
        self.save('nodes.json', {'nodes': self.c['nodes']})

    def subnet_id(self):
        return (f"/subscriptions/{self.c['subscription']}/resourceGroups/{self.c['resource_group']}/providers/"
                f"Microsoft.Network/virtualNetworks/{self.c['observer_vnet']}/subnets/{self.c['observer_subnet']}")

    def backend_id(self):
        return (f"/subscriptions/{self.c['subscription']}/resourceGroups/{self.c['resource_group']}/providers/"
                f"Microsoft.Network/loadBalancers/{self.c.get('load_balancer', self.c['network'] + '-observers')}/backendAddressPools/observers")

    def remove(self, name, disposable=False):
        if name == (self.c.get('public_rpc') or {}).get('issuer'):
            raise ValueError('Move the certificate issuer before removing this node')
        record_name = 'remove-' + name + '.json'
        record_path = self.state / record_name
        record = json.loads(record_path.read_text()) if record_path.exists() else None
        node = next((n for n in self.c['nodes'] if n['name'] == name), None)
        if node is None and record is None:
            raise ValueError('Unknown observer')
        if record and record.get('completed'):
            if node is None:
                return
            record = None
        print('Delete node VM and its exact attached disks/NIC/public IP/NSG:', name)
        if not self.apply:
            return
        others = [n for n in self.c['nodes'] if n['name'] != name]
        if not any(self.synced(n) for n in others):
            raise ValueError('Refuse removal without another synced observer')
        if disposable and not re.fullmatch(r'adiri-observer-backup-[a-f0-9]{8}', name):
            raise ValueError('Refusing disposable cleanup of a permanent observer')
        if record is None:
            vm = self.vm(node)
            if disposable and (vm.get('tags') or {}).get('purpose') != 'temporary-backup-observer':
                raise ValueError('Unowned temporary observer; inspect before cleanup')
            nics = [self.az('network', 'nic', 'show', '--ids', n['id']) for n in vm['networkProfile']['networkInterfaces']]
            resources = [('vm', vm['id'])]
            for nic in nics:
                resources.append(('network nic', nic['id']))
                resources.extend(('network public-ip', i['publicIPAddress']['id'])
                                 for i in nic['ipConfigurations'] if i.get('publicIPAddress'))
                nsg = nic.get('networkSecurityGroup', {}).get('id')
                if nsg and nsg.rsplit('/', 1)[-1] == name + '-nsg':
                    resources.append(('network nsg', nsg))
            resources.extend(('disk', disk) for disk in
                             [vm['storageProfile']['osDisk']['managedDisk']['id']] +
                             [d['managedDisk']['id'] for d in vm['storageProfile']['dataDisks']])
            record = {'node': node, 'resources': resources, 'stopped': False, 'disposable': disposable,
                      'principal': (vm.get('identity') or {}).get('principalId')}
            self.save(record_name, record)
        if disposable and not record.get('disposable'):
            raise ValueError('Cleanup manifest was not created for a disposable observer')
        if not record['stopped']:
            try:
                self.ssh(record['node'], 'install -d /run/telcoin\ntouch /run/telcoin/draining\n')
                time.sleep(self.c.get('drain_seconds', 30))
                self.ssh(record['node'], 'systemctl stop telcoin-observer\nsync\n')
            except subprocess.CalledProcessError:
                if not disposable: raise
                # This exact tagged helper carries no public traffic/stake. It may
                # be deleted even if a failed bootstrap left SSH unavailable.
            record['stopped'] = True
            self.save(record_name, record)
        # The manifest survives a partial deletion. Azure's current inventory lets a
        # retry skip resources already removed without relying on a deleted VM.
        present = {r['id'].lower() for r in self.az('resource', 'list', '-g', self.c['resource_group'])}
        for kind, identifier in record['resources']:
            if identifier.lower() in present:
                args = [*kind.split(), 'delete', '--ids', identifier]
                if kind in ('vm', 'disk'):
                    args.append('--yes')
                self.az(*args)
        if record['principal']:
            assignments = self.az('role', 'assignment', 'list', '--all', '--fill-principal-name', 'false', '--query',
                                  "[?principalId=='" + record['principal'] + "']")
            for assignment in assignments:
                self.az('role', 'assignment', 'delete', '--ids', assignment['id'])
        self.c['nodes'] = [n for n in self.c['nodes'] if n['name'] != name]
        self.save_profile()
        if self.c.get('readiness_mode') == 'native-consensus':
            for peer in self.c['nodes']:
                self.install_health(peer)
        record['completed'] = True
        self.save(record_name, record)
        print('Node removed from profile; shared pool resources retained.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default=str(ROOT / 'infra/pool/adiri.json'))
    parser.add_argument('--apply', action='store_true')
    sub = parser.add_subparsers(dest='command', required=True)
    sub.add_parser('plan')
    sub.add_parser('snapshot').add_argument('--node', help='Snapshot this node instead of the highest ordinal')
    sub.add_parser('prune')
    for name, argument in [('build', 'ref'), ('promote', 'image'), ('upgrade', 'image'),
                           ('replace-fresh', 'image'), ('install-health', 'node'), ('install-public-rpc', 'node'), ('add', 'env_file'), ('remove', 'node')]:
        sub.add_parser(name).add_argument(argument)
    sub.choices['add'].add_argument('--fresh', action='store_true', help='Create blank data disks and sync from genesis')
    sub.choices['add'].add_argument('--candidate-image', help='Explicit digest for a new node trial; does not promote')
    args = parser.parse_args()
    fleet = Fleet(json.loads(Path(args.config).read_text()), args.apply)
    fleet.config_path = Path(args.config).resolve()
    with (fleet.state / 'operation.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.command == 'plan':
            print(json.dumps({'network': fleet.c['network'], 'resource_group': fleet.c['resource_group'],
                              'upgrade_order': [n['name'] for n in upgrade_order(fleet.c['nodes'])],
                              'snapshot_interval_hours': fleet.c['snapshot_interval_hours'],
                              'retention_days': fleet.c['snapshot_retention_days'],
                              'automation_enabled': fleet.c['automation_enabled']}, indent=2))
        elif args.command in ('install-health', 'install-public-rpc'):
            getattr(fleet, args.command.replace('-', '_'))(next(n for n in fleet.c['nodes'] if n['name'] == args.node))
        elif args.command == 'snapshot':
            fleet.snapshot(args.node)
        elif args.command == 'add':
            fleet.add(args.env_file, args.candidate_image, fresh=args.fresh)
        else:
            argument = getattr(args, {'build': 'ref', 'promote': 'image', 'upgrade': 'image',
                                      'add': 'env_file', 'remove': 'node', 'replace-fresh': 'image'}.get(args.command, ''), None)
            getattr(fleet, args.command.replace('-', '_'))(*([argument] if argument is not None else []))


if __name__ == '__main__':
    try:
        main()
    except (ValueError, RuntimeError, OSError, subprocess.CalledProcessError, StopIteration) as error:
        print('Stopped safely:', str(error), file=sys.stderr)
        raise SystemExit(1)
