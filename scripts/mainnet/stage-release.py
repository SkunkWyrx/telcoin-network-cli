#!/usr/bin/env python3
"""Stage the approved mainnet release; never start a node or modify its identity."""
import argparse
import json
from pathlib import Path
import readiness

RELEASE = {
    'tag': 'v1.0.0',
    'commit': 'b70e685c1d88cdf3a9d2fdcd40431bbf0cab61a0',
    'image': 'ghcr.io/telcoin-association/tn-mainnet@sha256:e9999772de1280988db1720ec9731aaa03a8af19b75ab8459fc20daecdb0a1f4',
    'chain_id': 731,
    'hostname': 'rpc.oprail.com',
    'frontend_ip': '172.202.58.13',
}
SIGNERS = {
    'grantkee': '95A38484E1CBD31D773F6AF928FD56AD2F9FAE47',
    'MavenRain': '32F886ADE9C3A88218E4B67CA0A69159FC76DBFD',
}

GUEST = r'''python3 - <<'STAGE'
import hashlib,json,os,re,subprocess,tempfile,urllib.request
from pathlib import Path
release=__RELEASE__
signers=__SIGNERS__
fingerprint=__FINGERPRINT__
def run(*args):
 return subprocess.run(args,check=True,capture_output=True,text=True).stdout
def download(url,path):
 with urllib.request.urlopen(url,timeout=60) as response:path.write_bytes(response.read())
def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()
assert os.geteuid()==0
assert subprocess.run(['systemctl','is-enabled','telcoin-observer.service'],capture_output=True,text=True).stdout.strip()=='masked'
# is-active returns nonzero for inactive units.
assert subprocess.run(['systemctl','is-active','--quiet','telcoin-observer.service']).returncode!=0
assert not run('docker','ps','-q').strip()
assert digest(Path('/var/lib/telcoin/node-info.yaml'))==fingerprint
for name in ('db','consensus-db','static_files','node-keys'):
 assert os.path.ismount('/var/lib/telcoin/'+name),name
for name in ('bls.kw','primary.seed','worker.seed'):
 assert Path('/var/lib/telcoin/node-keys',name).is_file(),name
root=Path('/etc/telcoin/mainnet-releases');root.mkdir(mode=0o755,exist_ok=True)
dest=root/release['tag']
with tempfile.TemporaryDirectory(dir=root) as directory:
 work=Path(directory);os.chmod(work,0o755)
 home=work/'gnupg';home.mkdir(mode=0o700)
 download('https://raw.githubusercontent.com/Telcoin-Association/tn-release-signing/main/KEYS.md',work/'KEYS.md')
 key_table=(work/'KEYS.md').read_text()
 for handle,expected in signers.items():
  assert any(expected in row and '@'+handle in row and '| active |' in row for row in key_table.splitlines()),'Signer no longer active'
  # Check current main allowlist and the holder's independent GitHub key export.
  key=work/(handle+'.asc');other=work/(handle+'.github.asc')
  download('https://raw.githubusercontent.com/Telcoin-Association/tn-release-signing/main/keys/'+handle+'.asc',key)
  download('https://github.com/'+handle+'.gpg',other)
  for path in (key,other):
   listing=run('gpg','--homedir',str(home),'--batch','--with-colons','--show-keys',str(path))
   assert expected in [line.split(':')[9] for line in listing.splitlines() if line.startswith('fpr:')]
  run('gpg','--homedir',str(home),'--batch','--import',str(key))
 keyring=work/'trusted.gpg'
 keyring.write_bytes(subprocess.run(['gpg','--homedir',str(home),'--batch','--export',*signers.values()],check=True,capture_output=True).stdout)
 base='https://github.com/Telcoin-Association/telcoin-network/releases/download/'+release['tag']+'/'
 for name in ('SHA256SUMS','SHA256SUMS.asc','IMAGE_DIGEST'):download(base+name,work/name)
 status=run('gpgv','--homedir',str(home),'--status-fd','1','--keyring',str(keyring),str(work/'SHA256SUMS.asc'),str(work/'SHA256SUMS'))
 assert not any(re.search(r'\b'+bad+r'\b',status) for bad in ('BADSIG','ERRSIG','EXPSIG','EXPKEYSIG','REVKEYSIG'))
 valid=[line.split()[-1] for line in status.splitlines() if line.startswith('[GNUPG:] VALIDSIG ')]
 threshold=re.search(r'^Signatures required: ([0-9]+)\.',key_table,re.M)
 assert threshold and valid and all(value in signers.values() for value in valid)
 assert len(set(valid))>=int(threshold.group(1)),'Release signature threshold is not met'
 checks={}
 for line in (work/'SHA256SUMS').read_text().splitlines():
  value,name=line.split(maxsplit=1);checks[name.lstrip('*')]=value
 assert digest(work/'IMAGE_DIGEST')==checks['IMAGE_DIGEST']
 assert (work/'IMAGE_DIGEST').read_text().strip()==release['image']
 for name in ('genesis.yaml','committee.yaml','parameters.yaml'):
  rel='chain-configs/mainnet/'+name
  download('https://raw.githubusercontent.com/Telcoin-Association/telcoin-network/'+release['commit']+'/'+rel,work/name)
  assert digest(work/name)==checks[rel],name
 run('docker','pull',release['image'])
 version=run('docker','run','--rm','--network','none','--read-only','--entrypoint','/usr/local/bin/telcoin',release['image'],'--version')
 assert 'Version: 1.0.0' in version and release['commit'] in version
 assert re.search(r'^Build Features:\s*$',version,re.M),version
 # Help only: no data mount, keys, credentials or node process.
 help_text=run('docker','run','--rm','--network','none','--read-only','--entrypoint','/usr/local/bin/telcoin',release['image'],'node','--help')
 (work/'node-help.txt').write_text(help_text)
 report=dict(release,signers=valid,version=version,config_sha256={name:digest(work/name) for name in ('genesis.yaml','committee.yaml','parameters.yaml')},identity_sha256=fingerprint,service_started=False)
 (work/'release.json').write_text(json.dumps(report,indent=2)+'\n')
 if dest.exists():
  assert json.loads((dest/'release.json').read_text())==report,'Existing stage differs; do not overwrite'
 else:
  dest.mkdir(mode=0o755)
  for name in ('SHA256SUMS','SHA256SUMS.asc','IMAGE_DIGEST','genesis.yaml','committee.yaml','parameters.yaml','release.json','node-help.txt'):
   (work/name).replace(dest/name)
 assert digest(Path('/var/lib/telcoin/node-info.yaml'))==fingerprint
 assert subprocess.run(['systemctl','is-enabled','telcoin-observer.service'],capture_output=True,text=True).stdout.strip()=='masked'
 print(json.dumps(report))
STAGE
'''


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--node',choices=list(readiness.EXPECTED),action='append')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    nodes=args.node or list(readiness.EXPECTED)
    if not args.apply:
        print(json.dumps(dict(RELEASE,nodes=nodes,operation='verify signatures/config hashes; pull image; offline version/help only; leave masked'),indent=2));return
    results=[]
    for name in nodes:
        script=GUEST.replace('__RELEASE__',repr(RELEASE)).replace('__SIGNERS__',repr(SIGNERS)).replace('__FINGERPRINT__',repr(readiness.EXPECTED[name][1]))
        result=readiness.az('vm','run-command','invoke','-g',readiness.GROUP,'-n',name,'--command-id','RunShellScript','--scripts',script)
        output='\n'.join(v.get('message','') for v in result.get('value',[]))
        stdout=output.split('[stdout]',1)[-1].partition('[stderr]')[0].strip()
        try:report=json.loads(stdout)
        except ValueError:raise RuntimeError('Staging failed on '+name+': '+output) from None
        results.append(dict(node=name,**report))
        print(name+': verified and staged; observer remains masked',flush=True)
    if args.output:args.output.write_text(json.dumps(results,indent=2)+'\n')


if __name__=='__main__':main()
