#!/usr/bin/env python3
"""Explicit post-genesis activation of one existing, prepared mainnet observer."""
import argparse
import json
from urllib.parse import urlparse
import readiness


REFERENCE_GUEST = r'''python3 - <<'REFERENCE'
import json,urllib.request,urllib.error
reference=__REFERENCE__
result={}
if __CHECK_EGRESS__:
 try:
  with urllib.request.urlopen('https://api.ipify.org',timeout=10) as response:result['egress_ip']=response.read().decode().strip()
 except Exception as error:result['egress_error']=type(error).__name__
def rpc(method,params):
 request=urllib.request.Request(reference,data=json.dumps({'jsonrpc':'2.0','id':1,'method':method,'params':params}).encode(),headers={'Content-Type':'application/json'})
 with urllib.request.urlopen(request,timeout=10) as response:return json.load(response)['result']
try:
 result['chain_id']=int(rpc('eth_chainId',[]),16)
 result['head']=int(rpc('eth_blockNumber',[]),16)
 result['genesis_hash']=rpc('eth_getBlockByNumber',['0x0',False])['hash']
except Exception as error:
 result['error_type']=type(error).__name__
 if isinstance(error,urllib.error.HTTPError):result['http_status']=error.code
 elif isinstance(error,urllib.error.URLError):
  result['error_reason_type']=type(error.reason).__name__
  result['error_detail']=str(error.reason)
print(json.dumps(result))
REFERENCE
'''


def validate_reference_url(reference):
    url=urlparse(reference)
    if url.scheme!='https' or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError('Use an HTTPS reference without credentials or query strings')


def sample_reference(node,reference,check_egress=False):
    validate_reference_url(reference)
    script=REFERENCE_GUEST.replace('__REFERENCE__',repr(reference)).replace('__CHECK_EGRESS__',repr(check_egress))
    result=readiness.az('vm','run-command','invoke','-g',readiness.GROUP,'-n',node,'--command-id','RunShellScript','--scripts',script)
    text='\n'.join(v.get('message','') for v in result.get('value',[]))
    stdout=text.split('[stdout]',1)[-1].partition('[stderr]')[0].strip()
    try:return json.loads(stdout)
    except ValueError:raise RuntimeError('Observer reference probe did not return a valid report') from None


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--node',required=True,choices=list(readiness.EXPECTED))
    parser.add_argument('--reference-rpc',required=True)
    parser.add_argument('--apply',action='store_true',help='Explicit permission to start this observer after genesis')
    args=parser.parse_args()
    try:validate_reference_url(args.reference_rpc)
    except ValueError as error:parser.error(str(error))
    if not args.apply:
        print('POST-GENESIS ONLY: verify reference chain 731 and host preflight, authorize and start '+args.node+'. No changes made.');return
    reference=sample_reference(args.node,args.reference_rpc)
    if reference.get('error_type'):raise ValueError('Observer cannot query reference: '+reference['error_type'])
    if reference.get('chain_id')!=731:raise ValueError('Reference is not mainnet chain 731')
    genesis=reference['genesis_hash']
    import re
    if not re.fullmatch('0x[0-9a-fA-F]{64}',genesis):raise ValueError('Reference genesis hash is invalid')
    ip=readiness.az('network','public-ip','show','-g',readiness.GROUP,'-n',args.node+'-ip')['ipAddress']
    host=readiness.guest(args.node)
    issues=readiness.assess(args.node,host,ip)
    if issues:raise ValueError('Host preflight failed: '+', '.join(issues))
    approved={'reference_rpc':args.reference_rpc,'genesis_hash':genesis,'chain_id':731}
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
assert int(config['chain_id'],0)==731
config['reference_rpc']=approved['reference_rpc'];health.write_text(json.dumps(config,indent=2)+'\n')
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
    print('Next: python3 scripts/mainnet/readiness.py --runtime --reference-rpc '+args.reference_rpc+' --genesis-hash '+genesis)


if __name__=='__main__':main()
