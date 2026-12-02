#!/usr/bin/env python3
"""Install dormant startup tooling on existing mainnet hosts; never activate it."""
import argparse
import base64
import json
from pathlib import Path
import readiness
from importlib.util import spec_from_file_location, module_from_spec

spec = spec_from_file_location('stage_release', Path(__file__).with_name('stage-release.py'))
stage = module_from_spec(spec)
spec.loader.exec_module(stage)

UNIT = '''[Unit]
Description=OpRail mainnet observer (preserved ceremony identity)
Requires=docker.service
After=docker.service network-online.target
Wants=network-online.target
RequiresMountsFor=/var/lib/telcoin/db /var/lib/telcoin/consensus-db /var/lib/telcoin/static_files /var/lib/telcoin/node-keys
ConditionPathExists=/etc/telcoin/mainnet-activation-approved

[Service]
Type=simple
ExecStart=/usr/local/sbin/telcoin-start-prepared
ExecStop=-/usr/bin/docker stop --time 120 telcoin-observer
Restart=on-failure
RestartSec=15
TimeoutStartSec=120
TimeoutStopSec=150
KillMode=process
UMask=0077
LimitNOFILE=1048576

[Install]
WantedBy=multi-user.target
'''

GUEST = r'''python3 - <<'PREPARE'
import base64,hashlib,json,os,shutil,subprocess,tempfile,urllib.request
from pathlib import Path
payload=__PAYLOAD__
config=payload['config']
state=json.loads(Path('/mnt/telcoin-consensus/identity/preparation.json').read_text())
assert state['node_name']==config['node'] and state['node_info_sha256']==config['identity_sha256']
config['secret_version']=state['secret_version']
def run(*args,**kwargs):return subprocess.run(args,check=True,capture_output=True,**kwargs).stdout
def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()
assert subprocess.run(['systemctl','is-enabled','telcoin-observer.service'],capture_output=True,text=True).stdout.strip()=='masked'
assert subprocess.run(['systemctl','is-active','--quiet','telcoin-observer.service']).returncode!=0
assert not Path('/etc/telcoin/mainnet-activation-approved').exists()
assert not run('docker','ps','-q').strip()
assert digest(Path('/var/lib/telcoin/node-info.yaml'))==config['identity_sha256']
release=json.loads(Path('/etc/telcoin/mainnet-releases/v1.0.0/release.json').read_text())
assert release['image']==config['image'] and release['chain_id']==731
# Prove the new release can unlock the existing encrypted identity on a private
# RAM copy. Originals are never mounted into the tool container or rewritten.
def get(url,headers):
 with urllib.request.urlopen(urllib.request.Request(url,headers=headers),timeout=30) as response:return json.load(response)
token=get('http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01&resource=https%3A%2F%2Fvault.azure.net',{'Metadata':'true'})['access_token']
secret=get('https://oprail-mainnet-keys.vault.azure.net/secrets/'+config['secret']+'/'+config['secret_version']+'?api-version=7.4',{'Authorization':'Bearer '+token})['value']
with tempfile.TemporaryDirectory(dir='/dev/shm') as directory:
 copy=Path(directory)/'identity';copy.mkdir(mode=0o700)
 shutil.copytree('/var/lib/telcoin/node-keys',copy/'node-keys')
 shutil.copyfile('/var/lib/telcoin/node-info.yaml',copy/'node-info.yaml')
 run('docker','run','--rm','--pull=never','--network','none','--user','0:0','--cap-drop=ALL','--security-opt=no-new-privileges','--read-only','-i',
  '--mount','type=bind,src='+str(copy)+',dst=/identity',
  '--entrypoint','/usr/local/bin/telcoin',config['image'],'--log.file.max-files','0','-q','--datadir','/identity','--bls-passphrase-source','stdin',
  'keytool','generate','pop','--address','0',input=(secret+'\n').encode())
 assert digest(copy/'node-info.yaml')==config['identity_sha256'],'v1.0.0 identity recovery differs'
del secret
for name,encoded in payload['files'].items():
 path=Path(name);path.parent.mkdir(parents=True,exist_ok=True)
 content=base64.b64decode(encoded)
 if path.exists() and path.read_bytes()==content:continue
 temp=path.with_name(path.name+'.staging');temp.write_bytes(content)
 temp.chmod(0o755 if name.endswith('telcoin-start-prepared') else 0o644)
 temp.replace(path)
Path('/etc/telcoin/mainnet-runtime.json').write_text(json.dumps(config,indent=2)+'\n')
Path('/etc/telcoin/mainnet-runtime.json').chmod(0o600)
run('systemctl','daemon-reload')
assert subprocess.run(['systemctl','is-enabled','telcoin-observer.service'],capture_output=True,text=True).stdout.strip()=='masked'
assert digest(Path('/var/lib/telcoin/node-info.yaml'))==config['identity_sha256']
print(json.dumps({'prepared':True,'identity_recovery_verified':True,'service_masked':True,'activation_approved':False,'image':config['image']}))
PREPARE
'''


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--node',choices=list(readiness.EXPECTED),action='append')
    args=parser.parse_args()
    for index,name in enumerate(readiness.EXPECTED,1):
        if args.node and name not in args.node:continue
        config=dict(stage.RELEASE,node=name,identity_sha256=readiness.EXPECTED[name][1],vault='oprail-mainnet-keys',secret=f'observer-{index:02d}-bls-passphrase')
        files={'/usr/local/sbin/telcoin-start-prepared':Path(__file__).with_name('start-prepared.py').read_bytes(),
               '/usr/local/lib/systemd/system/telcoin-observer.service':UNIT.encode()}
        payload={'config':config,'files':{path:base64.b64encode(content).decode() for path,content in files.items()}}
        if not args.apply:print(json.dumps(dict(config,operation='offline RAM-copy identity proof and install dormant service; leave masked'),indent=2));continue
        script=GUEST.replace('__PAYLOAD__',repr(payload))
        result=readiness.az('vm','run-command','invoke','-g',readiness.GROUP,'-n',name,'--command-id','RunShellScript','--scripts',script)
        output='\n'.join(v.get('message','') for v in result.get('value',[]))
        stdout=output.split('[stdout]',1)[-1].partition('[stderr]')[0].strip()
        try:report=json.loads(stdout)
        except ValueError:raise RuntimeError('Runtime preparation failed on '+name+': '+output) from None
        print(name+': '+json.dumps(report),flush=True)


if __name__=='__main__':main()
