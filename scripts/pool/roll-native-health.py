#!/usr/bin/env python3
"""Restart one existing observer with native instrumentation, guarded by a serving native peer."""
import argparse
import base64
import json
from pathlib import Path
import subprocess
from fleet import ROOT
from native_health import settings


def instrument(source):
    marker='exec "$BINARY" node -vvv \\'
    if marker not in source:raise ValueError('Unrecognized entrypoint; inspect before changing it')
    if '--metrics' in source or '--healthcheck' in source:
        if '--metrics 127.0.0.1:9101' not in source or '--healthcheck 127.0.0.1:8080' not in source:
            raise ValueError('Conflicting instrumentation flags')
        return source
    return source.replace(marker,marker+'\n    --metrics 127.0.0.1:9101 --healthcheck 127.0.0.1:8080 \\')


GUEST=r'''python3 - <<'ROLL'
import base64,hashlib,json,subprocess,time,urllib.request,urllib.error
from pathlib import Path
__INSTRUMENT__
payload=__PAYLOAD__;config=payload['config'];drain=Path('/run/telcoin/draining')
def run(*args):return subprocess.run(args,check=True,capture_output=True,text=True).stdout.strip()
def get(url):
 try:
  with urllib.request.urlopen(url,timeout=4) as r:return json.load(r)
 except urllib.error.HTTPError as r:return json.load(r)
def keeper():
 s=get(payload['keeper_status']);p=get(payload['keeper_probe'])
 assert p.get('ready') is True and s.get('source')=='native-consensus' and s.get('ready') is True and s.get('rpc_healthy') is True and not s.get('draining') and not s.get('sample_stale'),'Keeper is not serving and strictly synced'
 assert s.get('chain_id')==config['chain_id'] and s.get('genesis_hash')==config['genesis_hash'],'Keeper network mismatch'
def rpc_ok():
 try:
  def rpc(m,p=[]):
   q=urllib.request.Request(config['local_rpc'],data=json.dumps({'jsonrpc':'2.0','id':1,'method':m,'params':p}).encode(),headers={'Content-Type':'application/json'})
   with urllib.request.urlopen(q,timeout=4) as r:return json.load(r)['result']
  return int(rpc('eth_chainId'),16)==config['chain_id'] and rpc('eth_getBlockByNumber',['0x0',False])['hash']==config['genesis_hash']
 except Exception:return False
assert not drain.exists(),'Target already drained'
assert run('systemctl','is-active','telcoin-observer')=='active'
assert run('docker','inspect','--format','{{.Config.Image}}','telcoin-observer')==payload['image'],'Running image changed'
assert ('IMAGE='+payload['image']) in Path('/etc/telcoin/image.conf').read_text()
keys=[Path('/var/lib/telcoin/node-keys')/n for n in ['bls.kw','primary.seed','worker.seed']]
assert all(k.is_file() for k in keys),'Missing identity: refuse key generation'
def identity():return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in keys+[Path('/var/lib/telcoin/node-info.yaml')] if p.exists()}
fingerprint=identity();assert rpc_ok();keeper()
files={p:base64.b64decode(v) for p,v in payload['files'].items()}
entry='/etc/telcoin/entrypoint.sh';files[entry]=instrument(Path(entry).read_text()).encode()
backup=Path('/var/lib/telcoin-native-rollout')/str(time.time_ns());backup.mkdir(parents=True,mode=0o700)
old={p:(Path(p).read_bytes(),Path(p).stat().st_mode&0o777) if Path(p).exists() else None for p in files}
for i,(p,value) in enumerate(old.items()):
 if value:(backup/str(i)).write_bytes(value[0])
(backup/'manifest.json').write_text(json.dumps({p:i for i,p in enumerate(old)}))
def write(p,b,mode):
 path=Path(p);path.parent.mkdir(parents=True,exist_ok=True);temp=path.with_name(path.name+'.native-next');temp.write_bytes(b);temp.chmod(mode);temp.replace(path)
changed=False
try:
 drain.parent.mkdir(exist_ok=True);drain.touch();time.sleep(30);keeper()
 changed=True
 for p,b in files.items():write(p,b,0o700 if p==entry else (0o600 if p.endswith('readiness.json') else 0o644))
 run('bash','-n',entry);run('systemctl','daemon-reload');run('systemctl','restart','telcoin-readiness');run('systemctl','restart','telcoin-observer')
 deadline=time.monotonic()+600;good=0
 while time.monotonic()<deadline:
  try:s=get('http://127.0.0.1:9090/status')
  except Exception:s={}
  good=good+1 if s.get('source')=='native-consensus' and s.get('ready') is True else 0
  if good>=3:break
  try:keeper()
  except Exception:
   if rpc_ok():drain.unlink(missing_ok=True)
  time.sleep(5)
 else:raise RuntimeError('Native readiness did not recover')
 assert identity()==fingerprint,'Identity changed'
 assert run('docker','inspect','--format','{{.Config.Image}}','telcoin-observer')==payload['image'],'Image changed'
 drain.unlink(missing_ok=True);deadline=time.monotonic()+120
 while time.monotonic()<deadline:
  p=get('http://127.0.0.1:9090/public-readyz')
  if p.get('ready') is True and p.get('degraded') is False:break
  time.sleep(5)
 else:raise RuntimeError('Target not admitted to normal public service')
 print(json.dumps({'rolled_out':True,'image_unchanged':True,'identity_unchanged':True,'native':s,'public':p,'backup':str(backup)}))
except Exception:
 if changed:
  subprocess.run(['systemctl','stop','telcoin-observer'],capture_output=True)
  for p,value in old.items():
   if value:write(p,*value)
   else:Path(p).unlink(missing_ok=True)
  subprocess.run(['systemctl','daemon-reload'],capture_output=True);subprocess.run(['systemctl','restart','telcoin-readiness'],capture_output=True);subprocess.run(['systemctl','start','telcoin-observer'],capture_output=True)
  deadline=time.monotonic()+90
  while not rpc_ok() and time.monotonic()<deadline:time.sleep(3)
 if rpc_ok():drain.unlink(missing_ok=True)
 raise
ROLL
'''


def main():
    import inspect
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config',required=True);parser.add_argument('--node',required=True)
    parser.add_argument('--keeper',required=True);parser.add_argument('--image',required=True)
    parser.add_argument('--apply',action='store_true');args=parser.parse_args()
    c=json.loads(Path(args.config).read_text())
    if args.node==args.keeper or any(n not in {p['name'] for p in c['nodes']} for n in [args.node,args.keeper]):parser.error('Choose two different inventory nodes')
    if not args.apply:print('Drain and restart only '+args.node+'; keep '+args.keeper+' serving on the existing image.');return
    def az(*a):return json.loads(subprocess.check_output(['az',*a,'--subscription',c['subscription'],'-o','json'],text=True))
    peers={}
    for n in c['nodes']:
        vm=az('vm','show','-g',c['resource_group'],'-n',n['name'])
        if vm.get('tags',{}).get('telcoin-chain')!=c['network']:raise ValueError('Wrong node network')
        nic=az('network','nic','show','--ids',vm['networkProfile']['networkInterfaces'][0]['id'])
        peers[n['name']]='http://'+nic['ipConfigurations'][0]['privateIPAddress']+':9090/status'
    policy=json.loads((ROOT/('infra/pool/'+c['network']+'-native-health.json')).read_text())
    if policy['coordinator'] not in peers:policy['coordinator']=sorted(peers)[0]
    config=settings(policy,args.node,peers)
    files={'/usr/local/lib/telcoin/native_health.py':(ROOT/'scripts/pool/native_health.py').read_bytes(),'/etc/systemd/system/telcoin-readiness.service':(ROOT/'infra/pool/native-readiness.service').read_bytes(),'/etc/telcoin/readiness.json':json.dumps(config).encode()}
    keeper=peers[args.keeper];payload={'config':config,'image':args.image,'files':{p:base64.b64encode(b).decode() for p,b in files.items()},'keeper_status':keeper,'keeper_probe':keeper.rsplit(':9090/',1)[0]+':19091/readyz'}
    script=GUEST.replace('__INSTRUMENT__',inspect.getsource(instrument)).replace('__PAYLOAD__',repr(payload))
    result=az('vm','run-command','invoke','-g',c['resource_group'],'-n',args.node,'--command-id','RunShellScript','--scripts',script)
    output='\n'.join(x.get('message','') for x in result.get('value',[]));print(output)
    if '"rolled_out": true' not in output:raise RuntimeError('Rollout failed; do not continue to another node')


if __name__=='__main__':main()
