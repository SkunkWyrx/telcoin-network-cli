#!/usr/bin/env python3
"""Explicit post-genesis activation of one existing, prepared mainnet observer."""
import argparse
import json
import readiness


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--node',required=True,choices=list(readiness.EXPECTED))
    parser.add_argument('--apply',action='store_true',help='Explicit permission to start this observer after genesis')
    args=parser.parse_args()
    if not args.apply:
        print('POST-GENESIS ONLY: validate prepared host and pinned genesis; start '+args.node+' with native consensus health. No changes made.');return
    genesis=readiness.GENESIS
    ip=readiness.az('network','public-ip','show','-g',readiness.GROUP,'-n',args.node+'-ip')['ipAddress']
    host=readiness.guest(args.node)
    issues=readiness.assess(args.node,host,ip)
    if issues:raise ValueError('Host preflight failed: '+', '.join(issues))
    approved={'genesis_hash':genesis,'chain_id':731,'readiness_mode':'native-consensus'}
    script=r'''python3 - <<'ACTIVATE'
import hashlib,json,subprocess
from pathlib import Path
approved=__APPROVED__
fingerprint=__FINGERPRINT__
assert hashlib.sha256(Path('/var/lib/telcoin/node-info.yaml').read_bytes()).hexdigest()==fingerprint
assert Path('/usr/local/sbin/telcoin-start-prepared').is_file()
assert Path('/etc/telcoin/mainnet-runtime.json').is_file()
assert Path('/dev/tpmrm0').exists() or Path('/dev/tpm0').exists()
assert not Path('/etc/telcoin/mainnet-activation-approved').exists(),'Already authorized; inspect state instead of reactivating'
health=Path('/etc/telcoin/readiness.json');config=json.loads(health.read_text())
assert int(str(config['chain_id']),0)==731
assert config['genesis_hash']==approved['genesis_hash'] and config['metrics_url']=='http://127.0.0.1:9101/metrics'
assert 'reference_rpc' not in config
marker=Path('/etc/telcoin/mainnet-activation-approved');marker.write_text(json.dumps(approved,indent=2)+'\n');marker.chmod(0o600)
for command in (['systemctl','unmask','telcoin-observer.service'],['systemctl','daemon-reload'],['systemctl','restart','telcoin-readiness.service'],['systemctl','enable','--now','telcoin-observer.service']):
 subprocess.run(command,check=True)
print('Mainnet observer explicitly activated; verify genesis and sync before public acceptance.')
ACTIVATE
'''.replace('__APPROVED__',repr(approved)).replace('__FINGERPRINT__',repr(readiness.EXPECTED[args.node][1]))
    result=readiness.az('vm','run-command','invoke','-g',readiness.GROUP,'-n',args.node,'--command-id','RunShellScript','--scripts',script)
    text='\n'.join(v.get('message','') for v in result.get('value',[]))
    if 'Mainnet observer explicitly activated;' not in text:raise RuntimeError(text)
    print(text)
    print('Next: python3 scripts/mainnet/readiness.py --runtime')


if __name__=='__main__':main()
