#!/usr/bin/env python3
"""Roll native health to ONE prepared observer, with a serving-peer guard and rollback."""
import argparse
import base64
import json
import inspect
from pathlib import Path
import readiness

ROOT=Path(__file__).resolve().parents[2]


def keeper_safe(probe,status,allow_legacy,genesis):
    if probe.get('ready') is not True:return False
    if status.get('source')=='native-consensus':
        return (status.get('ready') is True and status.get('rpc_healthy') is True
                and not status.get('sample_stale') and not status.get('draining')
                and status.get('chain_id')==731 and status.get('genesis_hash')==genesis)
    return allow_legacy


GUEST=r'''python3 - <<'ROLL'
import base64,hashlib,json,os,stat,subprocess,time,urllib.request,urllib.error
from pathlib import Path
__KEEPER_GUARD__
payload=__PAYLOAD__
config=payload['config'];name=config['node']
drain=Path('/run/telcoin/draining')
def run(*args):return subprocess.run(args,check=True,capture_output=True,text=True).stdout.strip()
def get(url):
 try:
  with urllib.request.urlopen(url,timeout=3) as response:return json.load(response)
 except urllib.error.HTTPError as error:return json.load(error)
def rpc(method,params=[]):
 request=urllib.request.Request('http://127.0.0.1:8545',data=json.dumps({'jsonrpc':'2.0','id':1,'method':method,'params':params}).encode(),headers={'Content-Type':'application/json'})
 with urllib.request.urlopen(request,timeout=3) as response:return json.load(response)['result']
def rpc_ok():
 try:return int(rpc('eth_chainId'),16)==731 and rpc('eth_getBlockByNumber',['0x0',False])['hash']==config['genesis_hash']
 except Exception:return False
def keeper_ready():
 probe=get(payload['keeper_probe'])
 status=get(payload['keeper_status'])
 assert keeper_safe(probe,status,payload['allow_legacy_keeper'],config['genesis_hash']),'Keeper must be serving and strictly healthy; refusing to change this observer'
def fingerprint():return hashlib.sha256(Path('/var/lib/telcoin/node-info.yaml').read_bytes()).hexdigest()
assert fingerprint()==payload['fingerprint']
assert run('systemctl','is-active','telcoin-observer')=='active'
assert not drain.exists(),'Node is already drained; inspect before changing it'
assert rpc_ok(),'Local RPC/genesis baseline failed'
keeper_ready()
backup=Path('/var/lib/telcoin-native-rollout')/str(time.time_ns());backup.mkdir(parents=True,mode=0o700)
old={};old_modes={}
for path in payload['files']:
 p=Path(path);old[path]=p.read_bytes() if p.exists() else None
 old_modes[path]=stat.S_IMODE(p.stat().st_mode) if p.exists() else 0o644
 if p.exists():(backup/str(len(old))).write_bytes(old[path])
(backup/'manifest.json').write_text(json.dumps({p:None if v is None else i for i,(p,v) in enumerate(old.items(),1)},indent=2))
def install(path,content,mode):
 p=Path(path);p.parent.mkdir(parents=True,exist_ok=True)
 temp=p.with_name(p.name+'.native-staging');temp.write_bytes(content);temp.chmod(mode);temp.replace(p)
changed=False
try:
 drain.parent.mkdir(exist_ok=True);drain.touch()
 # Let two Azure health probes fail before closing the process.
 time.sleep(payload['drain_seconds'])
 keeper_ready()
 changed=True
 for path,encoded in payload['files'].items():
  mode=0o755 if path.endswith('telcoin-start-prepared') else (0o600 if path.endswith('readiness.json') else 0o644)
  install(path,base64.b64decode(encoded),mode)
 run('systemctl','daemon-reload')
 run('systemctl','restart','telcoin-readiness')
 run('systemctl','restart','telcoin-observer')
 deadline=time.monotonic()+payload['timeout_seconds'];healthy=0;last={}
 while time.monotonic()<deadline:
  try:last=get('http://127.0.0.1:9090/status')
  except Exception:last={}
  healthy=healthy+1 if last.get('source')=='native-consensus' and last.get('ready') is True else 0
  if healthy>=3:break
  try:keeper_ready()
  except Exception:
   # If the keeper unexpectedly fails, expose our verified local RPC while
   # native gossip warms. The degraded selector preserves availability.
   if rpc_ok():drain.unlink(missing_ok=True)
  time.sleep(5)
 else:raise RuntimeError('Native consensus warmup timed out: '+str(last.get('reason')))
 assert fingerprint()==payload['fingerprint']
 drain.unlink(missing_ok=True)
 deadline=time.monotonic()+120
 while time.monotonic()<deadline:
  public=get('http://127.0.0.1:9090/public-readyz')
  if public.get('ready') is True and public.get('degraded') is False:break
  time.sleep(5)
 else:raise RuntimeError('Public native selection did not admit this healthy node')
 print(json.dumps({'node':name,'rolled_out':True,'native':last,'public':{k:public.get(k) for k in ['ready','degraded','reason','selected','handoff']},'identity_unchanged':True,'backup_directory':str(backup)}))
except Exception as error:
 if changed:
  subprocess.run(['systemctl','stop','telcoin-observer'],capture_output=True)
  for path,content in old.items():
   if content is None:Path(path).unlink(missing_ok=True)
   else:install(path,content,old_modes[path])
  subprocess.run(['systemctl','daemon-reload'],capture_output=True)
  subprocess.run(['systemctl','restart','telcoin-readiness'],capture_output=True)
  subprocess.run(['systemctl','start','telcoin-observer'],capture_output=True)
  deadline=time.monotonic()+90
  while not rpc_ok() and time.monotonic()<deadline:time.sleep(3)
 if rpc_ok():drain.unlink(missing_ok=True)
 print(json.dumps({'node':name,'rolled_out':False,'error_type':type(error).__name__,'error':str(error),'rpc_restored':rpc_ok(),'drained':drain.exists()}))
 raise
ROLL
'''


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--node',required=True,choices=list(readiness.EXPECTED))
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--allow-legacy-keeper',action='store_true',help='First node only: allow the existing RPC-only peer during initial migration')
    args=parser.parse_args()
    if args.allow_legacy_keeper and args.node!='mainnet-observer-1':parser.error('Upgrade observer 1 and verify native readiness before observer 2')
    if not args.apply:print('Guard peer RPC, drain, update local instrumentation, restart ONE node, wait for native sync and public selection.');return
    keeper=next(n for n in readiness.EXPECTED if n!=args.node)
    config=readiness.native_config(args.node)
    peer=config['peer_status_urls'][keeper]
    files={
        '/usr/local/sbin/telcoin-start-prepared':(ROOT/'scripts/mainnet/start-prepared.py').read_bytes(),
        '/usr/local/lib/telcoin/native_health.py':(ROOT/'scripts/pool/native_health.py').read_bytes(),
        '/etc/telcoin/readiness.json':json.dumps(config,indent=2).encode(),
        '/etc/systemd/system/telcoin-readiness.service':(ROOT/'infra/pool/native-readiness.service').read_bytes(),
    }
    payload={'config':config,'fingerprint':readiness.EXPECTED[args.node][1],
             'keeper_status':peer,'keeper_probe':peer.rsplit(':9090/',1)[0]+':19091/readyz',
             'allow_legacy_keeper':args.allow_legacy_keeper,'drain_seconds':30,'timeout_seconds':600,
             'files':{path:base64.b64encode(content).decode() for path,content in files.items()}}
    script=GUEST.replace('__PAYLOAD__',repr(payload)).replace('__KEEPER_GUARD__',inspect.getsource(keeper_safe))
    result=readiness.az('vm','run-command','invoke','-g',readiness.GROUP,'-n',args.node,'--command-id','RunShellScript','--scripts',script)
    text='\n'.join(v.get('message','') for v in result.get('value',[]))
    print(text)
    if '"rolled_out": true' not in text:raise RuntimeError('Native rollout failed; do not modify the next observer')


if __name__=='__main__':main()
