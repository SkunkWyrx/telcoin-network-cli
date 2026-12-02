#!/usr/bin/env python3
"""Read-only audit of the two pre-genesis hosts. Never starts services or reads secrets."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
import subprocess

SUBSCRIPTION = '8a149d4d-c52a-4432-929e-de754584e269'
GROUP = 'oprail-observer-mainnet'
EXPECTED = {
    'mainnet-observer-1': ('172.202.91.52', '7b4dc558accd70eedbde9922bd5ef2012804992d506c84d02a6f8deb1fe3b89c'),
    'mainnet-observer-2': ('20.9.67.253', '5cd3ad074c331db371cc0bc710f6e266fc152f0ecdf93de96395ebf08bdc6120'),
}
# Only public preparation fields and host health leave the guest. Private key and
# passphrase contents are never opened; private key files are checked by stat only.
GUEST_CHECK = r'''python3 - <<'CHECK'
import hashlib,json,os,platform,stat,subprocess,urllib.request
from pathlib import Path
try:
 def output(args):return subprocess.run(args,capture_output=True,text=True).stdout.strip()
 runtime = __RUNTIME__
 reference = __REFERENCE__
 expected_genesis = __GENESIS__
 service = __SERVICE__
 state=json.loads(Path('/mnt/telcoin-consensus/identity/preparation.json').read_text())
 paths=['/var/lib/telcoin/db','/var/lib/telcoin/consensus-db','/var/lib/telcoin/static_files','/var/lib/telcoin/node-keys']
 keys=[Path('/var/lib/telcoin/node-keys')/n for n in ['bls.kw','primary.seed','worker.seed']]
 modules=Path('/proc/modules').read_text()
 policy=output(['modprobe','--showconfig'])
 memory={line.split(':')[0]:int(line.split()[1])*1024 for line in Path('/proc/meminfo').read_text().splitlines()}
 result={
  'preparation':{k:state.get(k) for k in ['node_name','network','public_ip','backup_verified','runtime_enabled','node_info_sha256']},
  'node_info_sha256':hashlib.sha256(Path('/var/lib/telcoin/node-info.yaml').read_bytes()).hexdigest(),
  'service_state':output(['systemctl','is-active',service]),
  'service_enabled':output(['systemctl','is-enabled',service]),
  'service_restarts':output(['systemctl','show','-p','NRestarts','--value',service]),
  'service_exit_status':output(['systemctl','show','-p','ExecMainStatus','--value',service]),
  'containers_present':bool(output(['docker','ps','-aq','--filter','name=^/telcoin-observer$'])),
  'runtime_config_present':any(Path('/etc/telcoin',p).exists() for p in ['image.conf','observer.env']),
  'dormant_runtime_installed':Path('/usr/local/sbin/telcoin-start-prepared').is_file() and Path('/etc/telcoin/mainnet-runtime.json').is_file(),
  'activation_approved':Path('/etc/telcoin/mainnet-activation-approved').exists(),
  'staged_release_present':Path('/etc/telcoin/mainnet-releases/v1.0.0/release.json').is_file(),
  'tls_certificate_present':Path('/etc/telcoin/rpc-tls/fullchain.pem').is_file(),
  'proxy_service_state':output(['systemctl','is-active','telcoin-rpc-tls.service']),
  'mounts':{p:os.path.ismount(p) for p in paths},
  'identity_on_consensus_disk':os.stat('/var/lib/telcoin/node-keys').st_dev==os.stat('/mnt/telcoin-consensus').st_dev and os.stat('/mnt/telcoin-consensus').st_dev!=os.stat('/').st_dev,
  'key_files_private':all(p.is_file() and stat.S_IMODE(p.stat().st_mode)&0o077==0 for p in keys),
  'time_synced':output(['timedatectl','show','-p','NTPSynchronized','--value'])=='yes',
  'swap_bytes':memory['SwapTotal'],'memory_bytes':memory['MemTotal'],'cpus':os.cpu_count(),
  'tpm_present':Path('/dev/tpmrm0').exists() or Path('/dev/tpm0').exists(),
  'kernel':platform.release(),'systemd':output(['systemctl','--version']).splitlines()[0],
  'copy_fail_preflight_passes':not any(line.startswith('algif_aead ') for line in modules.splitlines()) and 'install algif_aead /bin/false' in policy,
  'disk_growth_enabled':output(['systemctl','is-enabled','telcoin-disk-growth.timer'])=='enabled',
  'filesystem_usage':output(['df','-h','/','/var/lib/telcoin/db','/var/lib/telcoin/consensus-db'])
 }
 if runtime:
  def rpc(url,method,params=[]):
   req=urllib.request.Request(url,data=json.dumps({'jsonrpc':'2.0','id':1,'method':method,'params':params}).encode(),headers={'Content-Type':'application/json'})
   with urllib.request.urlopen(req,timeout=5) as response:return json.load(response)['result']
  try:
   local='http://127.0.0.1:8545'
   chain=int(rpc(local,'eth_chainId'),16);head=int(rpc(local,'eth_blockNumber'),16)
   genesis=rpc(local,'eth_getBlockByNumber',['0x0',False])['hash']
   result['rpc']={'chain_id':chain,'head':head,'genesis_hash':genesis,'peer_count':int(rpc(local,'net_peerCount'),16),'syncing':rpc(local,'eth_syncing')}
   result['rpc']['expected_genesis_matches']=genesis==expected_genesis if expected_genesis else None
   if reference:
    ref_chain=int(rpc(reference,'eth_chainId'),16);ref_head=int(rpc(reference,'eth_blockNumber'),16)
    common=hex(min(head,ref_head))
    result['reference']={'chain_id':ref_chain,'head':ref_head,'lag':ref_head-head,
     'genesis_matches':rpc(reference,'eth_getBlockByNumber',['0x0',False])['hash']==genesis,
     'common_block_matches':rpc(reference,'eth_getBlockByNumber',[common,False])['hash']==rpc(local,'eth_getBlockByNumber',[common,False])['hash']}
  except Exception as error:result['rpc_error']=type(error).__name__
 print(json.dumps(result))
except Exception as error:
 print(json.dumps({'error':'Guest readiness inspection failed','error_type':type(error).__name__}))
CHECK
'''


def az(*args):
    result = subprocess.run(['az', *args, '--subscription', SUBSCRIPTION, '-o', 'json'], capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError('Azure read failed: ' + ' '.join(args[:2]))
    return json.loads(result.stdout or 'null')


def guest(name, runtime=False, reference=None, genesis=None, service='telcoin-observer.service'):
    script = (GUEST_CHECK.replace('__RUNTIME__', repr(runtime)).replace('__REFERENCE__', repr(reference))
              .replace('__GENESIS__', repr(genesis)).replace('__SERVICE__', repr(service)))
    data = az('vm', 'run-command', 'invoke', '-g', GROUP, '-n', name,
              '--command-id', 'RunShellScript', '--scripts', script)
    text = '\n'.join(v.get('message', '') for v in data.get('value', []))
    stdout = text.split('[stdout]', 1)[-1].partition('[stderr]')[0].strip()
    return json.loads(stdout)


def assess(name, host, ip, runtime=False):
    if host.get('error'):
        return [host['error']]
    expected_ip, fingerprint = EXPECTED[name]
    state = host.get('preparation', {})
    checks = {
        'public identity/IP changed': ip == expected_ip == state.get('public_ip'),
        'public identity fingerprint changed': host.get('node_info_sha256') == fingerprint == state.get('node_info_sha256'),
        'wrong preparation network/node': state.get('network') == 'mainnet' and state.get('node_name') == name,
        'identity recovery proof missing': state.get('backup_verified') is True,
        'node runtime unexpectedly enabled': state.get('runtime_enabled') is False,
        'node service is not masked/inactive': host.get('service_enabled') == 'masked' and host.get('service_state') == 'inactive',
        'unexpected runtime/container configuration': not host.get('containers_present') and not host.get('runtime_config_present'),
        'required persistent mount missing': bool(host.get('mounts')) and all(host['mounts'].values()),
        'identity is not on the persistent consensus disk': host.get('identity_on_consensus_disk') is True,
        'private-key permissions are too broad or a key is missing': host.get('key_files_private') is True,
        'clock is not synchronized': host.get('time_synced') is True,
        'TPM device is unavailable': host.get('tpm_present') is True,
        'swap is enabled': host.get('swap_bytes') == 0,
        'disk growth timer is disabled': host.get('disk_growth_enabled') is True,
        'Telcoin Copy Fail mitigation preflight fails': host.get('copy_fail_preflight_passes') is True,
    }
    if runtime:
        for reason in ['node runtime unexpectedly enabled', 'node service is not masked/inactive', 'unexpected runtime/container configuration']:
            checks.pop(reason)
        checks['node service is not active'] = host.get('service_state') == 'active'
        checks['local RPC is unavailable or on the wrong chain'] = host.get('rpc',{}).get('chain_id') == 731 and not host.get('rpc_error')
        checks['genesis differs from the approved hash'] = host.get('rpc',{}).get('expected_genesis_matches') is not False
        ref=host.get('reference',{})
        checks['sync has not been independently verified'] = (ref.get('chain_id') == 731 and abs(ref.get('lag',999999)) <= 3 and ref.get('genesis_matches') is True and ref.get('common_block_matches') is True)
    return [reason for reason, passed in checks.items() if not passed]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--runtime', action='store_true', help='Diagnose local mainnet RPC and reference sync after activation')
    parser.add_argument('--service-unit', choices=['telcoin-observer.service','telcoin.service'], default='telcoin-observer.service')
    parser.add_argument('--genesis-hash', help='Approved ceremony execution block-zero hash (0x plus 64 hex characters)')
    parser.add_argument('--rpc-hostname', default='rpc.oprail.com', help='Proposed public mainnet DNS name; read-only lookup')
    parser.add_argument('--reference-rpc', help='Optional approved reference; must return mainnet chain ID 731')
    parser.add_argument('--output', type=Path, help='Save the public-only readiness report')
    args = parser.parse_args()
    import re
    from urllib.parse import urlparse
    if args.genesis_hash and not re.fullmatch(r'0x[a-fA-F0-9]{64}',args.genesis_hash):parser.error('Invalid genesis hash')
    if args.genesis_hash:args.genesis_hash=args.genesis_hash.lower()
    if args.reference_rpc:
        url=urlparse(args.reference_rpc)
        if url.scheme!='https' or not url.hostname or url.username or url.password or url.query or url.fragment:
            parser.error('Use an HTTPS reference without embedded credentials, query strings or fragments')
    if (args.reference_rpc or args.genesis_hash) and not args.runtime:
        parser.error('Use --runtime for chain and genesis comparisons')
    if az('account', 'show')['id'] != SUBSCRIPTION:
        raise RuntimeError('Wrong subscription')
    report = {'checked_at': datetime.now(timezone.utc).isoformat(), 'resource_group': GROUP, 'nodes': [],
              'launch_ready': False, 'launch_pending': [
                  'Approved mainnet runtime release and signature/digest verification',
                  'Approved genesis, committee and parameters with verified hashes',
                  'In-place activation procedure that preserves the prepared identities',
                  'Mainnet runtime, readiness, TLS and monitoring installation and live acceptance tests']}
    def inspect(name):
        ip = az('network', 'public-ip', 'show', '-g', GROUP, '-n', name+'-ip')['ipAddress']
        host = guest(name, args.runtime, args.reference_rpc, args.genesis_hash, args.service_unit)
        return {'name': name, 'public_ip': ip, 'checks': host, 'issues': assess(name, host, ip, args.runtime)}
    with ThreadPoolExecutor(max_workers=2) as workers:
        report['nodes'] = list(workers.map(inspect, EXPECTED))
    for vault, names in [('oprail-mainnet-keys', ['observer-01-bls-passphrase','observer-02-bls-passphrase']),
                         ('oprail-mainnet-backup', ['observer-01-identity-backup','observer-02-identity-backup'])]:
        rows = az('keyvault', 'secret', 'list', '--vault-name', vault)
        enabled = {x['name'] for x in rows if x.get('attributes', {}).get('enabled')}
        report[vault] = {'expected_secret_metadata_enabled': set(names) <= enabled}
    frontend = az('network','public-ip','show','-g',GROUP,'-n','mainnet-observers-public-ip')['ipAddress']
    try:
        addresses = sorted({x[4][0] for x in socket.getaddrinfo(args.rpc_hostname,443,socket.AF_INET)})
    except socket.gaierror:
        addresses = []
    report['public_rpc'] = {'hostname':args.rpc_hostname,'frontend_ip':frontend,'dns_addresses':addresses,
                            'dns_points_to_frontend':frontend in addresses}
    if not args.reference_rpc:
        report['launch_pending'].append('Approved independent reference RPC returning chain ID 731')
    if not args.runtime and all(n['checks'].get('staged_release_present') and n['checks'].get('dormant_runtime_installed') for n in report['nodes']):
        report['launch_pending'] = [
            'Explicit post-genesis activation of the prepared v1.0.0 runtime',
            'Approved independent reference RPC returning chain ID 731',
            'Public DNS/TLS/load-balancer acceptance and mainnet monitoring']
    if args.runtime:
        report['launch_pending'] = ['Approved runtime/config provenance attestation', 'Public DNS/TLS/load-balancer and monitoring acceptance checks']
        if not args.reference_rpc:report['launch_pending'].append('Approved independent mainnet reference RPC')
    report['phase'] = 'runtime' if args.runtime else 'prepared'
    report['runtime_verified' if args.runtime else 'hosts_prepared'] = all(not n['issues'] for n in report['nodes']) and all(
        report[v]['expected_secret_metadata_enabled'] for v in ['oprail-mainnet-keys','oprail-mainnet-backup'])
    text = json.dumps(report, indent=2)
    if args.output:
        args.output.write_text(text+'\n')
    print(text)
    return 0 if report['runtime_verified' if args.runtime else 'hosts_prepared'] else 2


if __name__ == '__main__':
    raise SystemExit(main())
