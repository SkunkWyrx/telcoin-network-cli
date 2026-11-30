#!/usr/bin/env python3
"""Trusted runner entry point. Never accept an env path or shell command from the web."""
import argparse
import fcntl
import json
import os
import secrets
import shlex
from pathlib import Path
import re
import uuid
from datetime import datetime, timezone
from fleet import Fleet, ROOT
from policy import pinned_image


def validate(operation, argument):
    patterns = {'rpc-keys-sync': r'cluster', 'check': r'cluster', 'add': r'[1-9][0-9]?', 'remove': r'[A-Za-z0-9][A-Za-z0-9-]{0,63}',
                'snapshot': r'[A-Za-z0-9][A-Za-z0-9-]{0,63}',
                'build': r'refs/(tags|heads)/[A-Za-z0-9._/-]+',
                'fresh-ref': r'refs/heads/[A-Za-z0-9][A-Za-z0-9._/-]*',
                'fresh-tag': r'v[0-9]+\.[0-9]+\.[0-9]+(?:[.-][A-Za-z0-9._-]+)?',
                'upgrade-tag': r'v[0-9]+\.[0-9]+\.[0-9]+(?:[.-][A-Za-z0-9._-]+)?',
                'recover-tag': r'v[0-9]+\.[0-9]+\.[0-9]+(?:[.-][A-Za-z0-9._-]+)?',
                'replace': r'[a-z0-9./-]+@sha256:[a-f0-9]{64}',
                'upgrade': r'[a-z0-9./-]+@sha256:[a-f0-9]{64}'}
    if operation not in patterns or len(argument) > 300 or not re.fullmatch(patterns[operation], argument):
        raise ValueError('Invalid management operation')


def reconcile(fleet, public=False):
    """Refuse stale inventory before allowing destructive or snapshot-based operations."""
    name = fleet.c.get('load_balancer', fleet.c['network'] + '-observers')
    if public:
        name = (fleet.c.get('public_rpc') or {}).get('load_balancer')
        if not isinstance(name,str) or not name:
            raise ValueError('Explicit public RPC load balancer is required for proxy sync')
    pool = fleet.az('network', 'lb', 'address-pool', 'show', '-g', fleet.c['resource_group'],
                    '--lb-name', name, '-n', 'observers')
    configurations = {item['id'].lower(): item['id'] for item in pool.get('backendIPConfigurations', [])}
    for address in pool.get('loadBalancerBackendAddresses', []):
        identifier = address.get('networkInterfaceIPConfiguration', {}).get('id')
        if not identifier:
            raise ValueError('IP-based backend inventory is not supported')
        configurations[identifier.lower()] = identifier
    actual = set()
    root = f"/subscriptions/{fleet.c['subscription']}/resourceGroups/{fleet.c['resource_group']}/providers/"
    for identifier in configurations.values():
        marker = identifier.lower().find('/ipconfigurations/')
        if marker < 0:
            raise ValueError('Invalid backend NIC configuration reference')
        nic_id = identifier[:marker]
        if not nic_id.lower().startswith((root + 'Microsoft.Network/networkInterfaces/').lower()):
            raise ValueError('Backend outside managed resource group')
        nic = fleet.az('network', 'nic', 'show', '--ids', nic_id)
        vm_id = nic.get('virtualMachine', {}).get('id', '')
        if not vm_id.lower().startswith((root + 'Microsoft.Compute/virtualMachines/').lower()):
            raise ValueError('Unexpected VM scope')
        actual.add(vm_id.rsplit('/', 1)[-1])
    if actual != {node['name'] for node in fleet.c['nodes']}:
        raise ValueError('Load-balancer membership differs from controller inventory; reconcile before changing nodes')
    if not actual:
        raise ValueError('No existing pool members')
    return actual


def run(fleet, operation, argument, env_root=Path('/etc/oprail-observers')):
    validate(operation, argument)
    if operation == 'fresh-ref' and fleet.c['network'] != 'adiri':
        raise ValueError('Branch-based fresh database trials are limited to Adiri')
    release_ref = argument if operation == 'fresh-ref' else 'refs/tags/' + argument
    if operation == 'build':
        fleet.build(argument)
        return
    pending_replacement = fleet.state / 'replacement.json' if operation in ('fresh-tag', 'fresh-ref', 'replace') else None
    if pending_replacement and pending_replacement.exists():
        replacement = json.loads(pending_replacement.read_text())
        retiring = [s for s in replacement['steps'] if s['stage'] == 'retiring']
        # Only finish the exact persisted cleanup before checking live membership.
        for step in retiring:
            release_file = 'candidate.json' if operation in ('fresh-tag', 'fresh-ref') else 'latest-release.json'
            candidate = json.loads((fleet.state / release_file).read_text())
            matches = (candidate.get('ref') == release_ref if operation in ('fresh-tag', 'fresh-ref')
                       else candidate.get('validated') and candidate['image'] == argument)
            if (candidate.get('network') != fleet.c['network'] or not matches or
                    candidate['image'] != replacement['image']):
                raise ValueError('Resume the active replacement with its original reference')
            new = next(n for n in fleet.c['nodes'] if n['name'] == step['name'])
            fleet.wait_synced(new)
            fleet.remove(step['old']['name'])
            step['stage'] = 'completed'
            fleet.save('replacement.json', replacement)
    actual = reconcile(fleet, public=operation == 'rpc-keys-sync')
    if operation == 'rpc-keys-sync':
        for node in fleet.c['nodes']:
            fleet.configure_api_keys(node)
    elif operation == 'check':
        for node in fleet.c['nodes']:
            fleet.vm(node)
            if not fleet.synced(node):
                raise ValueError('Observer is not synced or SSH is unavailable: ' + node['name'])
            print('Verified managed VM, SSH and sync: ' + node['name'], flush=True)
        print('Read-only cluster check passed; no node changes requested.', flush=True)
    elif operation == 'snapshot':
        if argument not in actual:
            raise ValueError('Snapshot source is not in the managed pool')
        from backup_strategy import capture
        capture(fleet, argument)
    elif operation == 'remove':
        if argument == (fleet.c.get('public_rpc') or {}).get('issuer'):
            raise ValueError('Move the certificate issuer before removing this node')
        if len(actual) < 2 or argument not in actual:
            raise ValueError('Cannot remove final or unknown observer')
        fleet.remove(argument)
    elif operation in ('upgrade-tag', 'recover-tag', 'fresh-tag', 'fresh-ref'):
        if fleet.c['network'] == 'mainnet' and 'adiri' in argument:
            raise ValueError('Mainnet upgrades require a mainnet release tag')
        if operation != 'fresh-ref' and fleet.c['network'] == 'adiri' and not argument.endswith('-adiri'):
            raise ValueError('Adiri upgrades require an Adiri release tag')
        pending = fleet.state / 'replacement.json'
        if operation in ('fresh-tag', 'fresh-ref') and pending.exists():
            previous = json.loads(pending.read_text())
            if previous['status'] != 'completed':
                candidate = json.loads((fleet.state / 'candidate.json').read_text())
                if (candidate.get('network') != fleet.c['network'] or
                        candidate.get('ref') != release_ref or candidate['image'] != previous['image']):
                    raise ValueError('Resume the active replacement with its original reference')
                fleet.replace_fresh(previous['image'])
                fleet.promote(previous['image'])
                return
        if operation in ('upgrade-tag', 'fresh-tag'):
            print('Stage: resolve tag and build pinned candidate', flush=True)
            fleet.build(release_ref)
        release = json.loads((fleet.state / 'candidate.json').read_text())
        if release.get('network') != fleet.c['network'] or release.get('ref') != release_ref:
            raise ValueError('Build candidate does not match requested network and reference')
        image = pinned_image(release['image'])
        print('Stage: roll out one node at a time with sync gates', flush=True)
        if operation in ('fresh-tag', 'fresh-ref'):
            fleet.replace_fresh(image)
        elif operation == 'recover-tag':
            print('Explicit recovery: cold backup of each node before migration; first node must sync before continuing', flush=True)
            fleet.upgrade(image, recovery=True)
        else:
            fleet.upgrade(image)
        print('Stage: promote only after all nodes pass rollout', flush=True)
        fleet.promote(image)
    elif operation in ('upgrade', 'replace'):
        image = pinned_image(argument)
        release = json.loads((fleet.state / 'latest-release.json').read_text())
        if release.get('network') != fleet.c['network'] or not release.get('validated') or release['image'] != image:
            raise ValueError('Only the validated promoted release for this network may be deployed')
        if operation == 'replace':
            fleet.replace_fresh(image)
        else:
            fleet.upgrade(image)
    elif operation == 'add':
        # Slot files are operator-provisioned secrets, never browser-supplied paths.
        path = env_root / fleet.c['network'] / f'node-{argument}.env'
        if not path.is_file():
            template = env_root / fleet.c['network'] / 'template.env'
            if not template.is_file():
                raise ValueError('Configure the network node template on the runner first')
            prefix = fleet.c.get('node_name_prefix', 'telcoin-observer-vm-')
            dns = fleet.c.get('dns_label_prefix', 'adiri-oprail-observer-' if fleet.c['network'] == 'adiri' else '')
            if not dns or not re.fullmatch(r'[A-Za-z0-9-]+', prefix) or not re.fullmatch(r'[a-z0-9-]+', dns):
                raise ValueError('Configure safe network-specific node name prefixes')
            slots = fleet.state / 'node-slots'
            slots.mkdir(mode=0o700, exist_ok=True)
            path = slots / f'node-{argument}.env'
            if not path.exists():
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'w') as output:
                    output.write('source ' + shlex.quote(str(template)) + '\n')
                    output.write('VM_NAME=' + prefix + argument + '\n')
                    output.write('VM_DNS_LABEL=' + dns + argument + '\n')
                    output.write('TN_BLS_PASSPHRASE=' + secrets.token_hex(32) + '\n')
        fleet.add(str(path))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', required=True)
    p.add_argument('--expected-network', choices=['adiri', 'mainnet'])
    p.add_argument('--operation', required=True)
    p.add_argument('--argument', required=True)
    p.add_argument('--request-id', required=True)
    args = p.parse_args()
    request_id = str(uuid.UUID(args.request_id))
    config = json.loads(Path(args.config).read_text())
    defaults = ROOT / 'infra/pool' / (config['network'] + '.json')
    if 'storage' not in config and defaults.is_file():
        config['storage'] = json.loads(defaults.read_text()).get('storage', {})
    if defaults.is_file() and config.get('public_rpc') and 'api_keys' not in config['public_rpc']:
        keys = json.loads(defaults.read_text()).get('public_rpc', {}).get('api_keys')
        if keys:
            config['public_rpc']['api_keys'] = keys
    if args.expected_network and config['network'] != args.expected_network:
        raise ValueError('Controller profile does not match the requested network')
    fleet = Fleet(config, apply=True)
    fleet.config_path = Path(args.config).resolve()
    with (fleet.state / 'operation.lock').open('w') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        name = 'request-' + request_id + '.json'
        if (fleet.state / name).exists():
            raise ValueError('This request was already started; inspect its result instead of re-running')
        record = {'request_id': request_id, 'operation': args.operation, 'argument': args.argument,
                  'started_at': datetime.now(timezone.utc).isoformat(), 'status': 'running'}
        fleet.save(name, record)
        try:
            run(fleet, args.operation, args.argument)
        except Exception:
            fleet.save(name, {**record, 'status': 'failed', 'finished_at': datetime.now(timezone.utc).isoformat()})
            raise
        fleet.save(name, {**record, 'status': 'completed', 'finished_at': datetime.now(timezone.utc).isoformat()})


if __name__ == '__main__':
    main()
