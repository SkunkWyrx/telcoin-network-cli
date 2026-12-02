#!/usr/bin/env python3
"""Prepare mainnet HTTPS sidecars independently of the masked observer services."""
import argparse
import base64
import json
from pathlib import Path
import readiness

ROOT = Path(__file__).resolve().parents[2]
HOST = 'rpc.oprail.com'
FRONTEND = '172.202.58.13'
NAMESERVERS = {'ns1-09.azure-dns.com', 'ns2-09.azure-dns.net', 'ns3-09.azure-dns.org', 'ns4-09.azure-dns.info'}
CERT_ARGS = '--config-dir /var/lib/oprail-acme-mainnet/config --work-dir /var/lib/oprail-acme-mainnet/work --logs-dir /var/lib/oprail-acme-mainnet/logs'
DEPLOY = '''#!/usr/bin/env bash
set -euo pipefail
umask 077
test "$RENEWED_LINEAGE" = /var/lib/oprail-acme-mainnet/config/live/mainnet-rpc
python3 - <<'VALIDATE'
import importlib.util
from pathlib import Path
spec=importlib.util.spec_from_file_location('cert_sync','/etc/telcoin/cert-sync.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
module.validate(Path('/var/lib/oprail-acme-mainnet/config/live/mainnet-rpc'),'rpc.oprail.com')
VALIDATE
work=$(mktemp -d /etc/telcoin/rpc-tls/.renew.XXXXXX)
restore=true
for name in fullchain.pem privkey.pem; do
  if test -f "/etc/telcoin/rpc-tls/$name"; then cp "/etc/telcoin/rpc-tls/$name" "$work/$name"; fi
done
cleanup() {
  if test "$restore" = true; then
    for name in fullchain.pem privkey.pem; do
      if test -f "$work/$name"; then cp "$work/$name" "/etc/telcoin/rpc-tls/$name"; fi
    done
    if systemctl is-active --quiet telcoin-rpc-tls; then systemctl reload telcoin-rpc-tls || true; fi
  fi
  rm -rf -- "$work"
}
trap cleanup EXIT
install -m 0600 "$RENEWED_LINEAGE/fullchain.pem" /etc/telcoin/rpc-tls/fullchain.pem
install -m 0600 "$RENEWED_LINEAGE/privkey.pem" /etc/telcoin/rpc-tls/privkey.pem
python3 /etc/telcoin/cert-sync.py publish
if systemctl is-active --quiet telcoin-rpc-tls; then
  docker exec telcoin-rpc-tls nginx -t -c /rpc-tls/nginx.conf
  systemctl reload telcoin-rpc-tls
fi
restore=false
'''

GUEST = r'''python3 - <<'PUBLIC'
import base64,json,os,subprocess
from pathlib import Path
payload=__PAYLOAD__
def run(*args):return subprocess.run(args,check=True,capture_output=True,text=True).stdout.strip()
assert subprocess.run(['systemctl','is-enabled','telcoin-observer.service'],capture_output=True,text=True).stdout.strip()=='masked'
assert subprocess.run(['systemctl','is-active','--quiet','telcoin-observer.service']).returncode!=0
if payload['leader']:
 run('apt-get','update','-qq')
 run('apt-get','install','-y','-qq','certbot','dnsutils')
run('docker','pull','nginx:stable')
image=json.loads(run('docker','image','inspect','nginx:stable','--format','{{json .RepoDigests}}'))[0]
assert image.startswith('nginx@sha256:')
for name,encoded in payload['files'].items():
 path=Path(name);path.parent.mkdir(parents=True,exist_ok=True)
 content=base64.b64decode(encoded).replace(b'@IMAGE@',image.encode())
 temp=path.with_name(path.name+'.staging');temp.write_bytes(content)
 temp.chmod(0o755 if name.endswith('.sh') or name.endswith('oprail-acme-dns') else 0o644)
 temp.replace(path)
Path('/etc/telcoin/rpc-tls').chmod(0o700)
run('systemctl','daemon-reload')
run('systemctl','enable','--now','telcoin-readiness.service')
assert subprocess.run(['systemctl','is-enabled','telcoin-observer.service'],capture_output=True,text=True).stdout.strip()=='masked'
print(json.dumps({'public_proxy_prepared':True,'hostname':'rpc.oprail.com','image':image,'observer_still_masked':True,'certificate_pending':not Path('/etc/telcoin/rpc-tls/fullchain.pem').exists()}))
PUBLIC
'''


def invoke(name, script):
    script='set -e\n'+script+'\nprintf \'\nOPRAIL_PUBLIC_PREPARED_OK\n\'\n'
    result=readiness.az('vm','run-command','invoke','-g',readiness.GROUP,'-n',name,'--command-id','RunShellScript','--scripts',script)
    text='\n'.join(v.get('message','') for v in result.get('value',[]))
    print(name+': '+text,flush=True)
    if 'OPRAIL_PUBLIC_PREPARED_OK' not in text:raise RuntimeError('Public RPC preparation failed on '+name)
    return text


def render_proxy(private_ip,rate_limits_enabled=None):
    proxy=(ROOT/'infra/rpc-tls/nginx-public.conf.in').read_text().replace('@FRONTEND_IP@',FRONTEND).replace('@HOSTNAME@',HOST).replace('@BACKEND_IP@',private_ip)
    if rate_limits_enabled is None:
        rate_limits_enabled=json.loads((ROOT/'infra/pool/mainnet-rpc-proxy.json').read_text())['rate_limits_enabled']
    if not rate_limits_enabled:
        proxy='\n'.join(line for line in proxy.splitlines() if not line.lstrip().startswith(('limit_req_zone ','limit_req ','limit_req_status ')))+'\n'
        proxy='# TEMPORARY 2026-12-02: mainnet request rate limits paused for onboarding.\n# Restore rate_limits_enabled in infra/pool/mainnet-rpc-proxy.json and gracefully reload.\n'+proxy
    return proxy


def files(private_ip,leader):
    proxy=render_proxy(private_ip)
    service=(ROOT/'infra/rpc-tls/telcoin-rpc-tls.service.in').read_text().replace('@FRONTEND_IP@',FRONTEND)
    result={
        '/etc/telcoin/rpc-tls/nginx.conf':proxy,
        '/etc/systemd/system/telcoin-rpc-tls.service':service,
        '/etc/telcoin/cert-sync.py':(ROOT/'infra/rpc-tls/cert-sync.py').read_text(),
        '/etc/telcoin/cert-sync.json':json.dumps({'vault':'oprail-mainnet-rpc-tls','secret':'rpc-tls-bundle','hostname':HOST,'frontend':FRONTEND}),
        '/usr/local/lib/telcoin/health.py':(ROOT/'scripts/pool/health.py').read_text(),
        '/etc/telcoin/readiness.json':json.dumps({'local_rpc':'http://127.0.0.1:8545','reference_rpc':'','chain_id':'0x2db','max_lag':3,'poll_seconds':10,'health_ttl_seconds':30}),
        '/etc/systemd/system/telcoin-readiness.service':(ROOT/'infra/pool/readiness.service').read_text(),
        '/etc/systemd/system/oprail-rpc-cert-sync.service':(ROOT/'infra/rpc-tls/oprail-rpc-cert-sync.service').read_text().replace('Adiri','mainnet'),
        '/etc/systemd/system/oprail-rpc-cert-sync.timer':(ROOT/'infra/rpc-tls/oprail-rpc-cert-sync.timer').read_text().replace('Adiri','mainnet'),
    }
    if leader:
        result.update({
            '/usr/local/sbin/oprail-acme-dns':(ROOT/'infra/rpc-tls/acme-azure-dns.py').read_text(),
            '/etc/telcoin/acme/mainnet-deploy.sh':DEPLOY,
            '/etc/systemd/system/oprail-rpc-renew.timer':(ROOT/'infra/rpc-tls/oprail-rpc-renew.timer').read_text().replace('Adiri','mainnet'),
            '/etc/systemd/system/oprail-rpc-renew.service':'[Unit]\nDescription=Renew mainnet RPC TLS\nAfter=network-online.target\n[Service]\nType=oneshot\nUMask=0077\nTimeoutStartSec=15min\nExecStart=/usr/bin/certbot renew --non-interactive --cert-name mainnet-rpc --deploy-hook /etc/telcoin/acme/mainnet-deploy.sh '+CERT_ARGS+'\n',
        })
    return result


def proxy_start_script():
    # nginx -t opens the configured listen sockets. The validation container
    # therefore needs the same host network and floating frontend IP as the unit.
    return ('set -e\npython3 /etc/telcoin/cert-sync.py pull\n'
            '/usr/sbin/ip address replace '+FRONTEND+'/32 dev lo\n'
            'docker run --rm --network host --entrypoint nginx -v /etc/telcoin/rpc-tls:/rpc-tls:ro nginx:stable -t -c /rpc-tls/nginx.conf\n'
            'systemctl enable --now telcoin-rpc-tls.service oprail-rpc-cert-sync.timer\n'
            'systemctl is-enabled telcoin-observer.service || test "$(systemctl is-enabled telcoin-observer.service)" = masked\n')


RELOAD_GUEST = r'''python3 - <<'RELOAD'
import base64,hashlib,json,subprocess
from pathlib import Path
content=base64.b64decode(__CONTENT__)
def run(*args):return subprocess.run(args,check=True,capture_output=True,text=True).stdout.strip()
def state():return subprocess.run(['systemctl','is-active','telcoin-observer.service'],capture_output=True,text=True).stdout.strip()
before=state()
identity=hashlib.sha256(Path('/var/lib/telcoin/node-info.yaml').read_bytes()).hexdigest()
assert identity==__FINGERPRINT__
assert run('systemctl','is-active','telcoin-rpc-tls')=='active'
path=Path('/etc/telcoin/rpc-tls/nginx.conf');old=path.read_bytes()
backup=path.with_name('nginx.conf.before-rate-limit-pause-20261202')
if not backup.exists():backup.write_bytes(old);backup.chmod(0o600)
def install(data):
 temp=path.with_name('nginx.conf.staging');temp.write_bytes(data);temp.chmod(0o644);temp.replace(path)
try:
 install(content)
 run('docker','exec','telcoin-rpc-tls','nginx','-t','-c','/rpc-tls/nginx.conf')
 run('systemctl','reload','telcoin-rpc-tls')
except Exception:
 install(old)
 subprocess.run(['systemctl','reload','telcoin-rpc-tls'],capture_output=True)
 raise
assert state()==before
assert hashlib.sha256(Path('/var/lib/telcoin/node-info.yaml').read_bytes()).hexdigest()==identity
print(json.dumps({'config_reloaded':True,'rate_limits_enabled':any(line.lstrip().startswith('limit_req ') for line in content.decode().splitlines()),'observer_state_unchanged':before,'identity_unchanged':True}))
RELOAD
'''


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    mode=parser.add_mutually_exclusive_group()
    mode.add_argument('--issue-certificate',action='store_true',help='Requires public A/NS delegation; starts proxy sidecars only')
    mode.add_argument('--reload-config',action='store_true',help='Gracefully reload proxy configuration only; never restart observers')
    args=parser.parse_args()
    if not args.apply:print('Prepare HTTPS/readiness on both existing hosts; observers remain masked. Add --issue-certificate after DNS delegation.');return
    import subprocess,sys
    # Apply the mainnet source policy before starting any new public proxy.
    # Omitted --operator-ip preserves its existing Azure-only /32 rule.
    subprocess.run([sys.executable,str(Path(__file__).with_name('rpc-firewall.py')),'--apply'],check=True)
    if args.reload_config:
        for name in readiness.EXPECTED:
            nic=readiness.az('network','nic','show','-g',readiness.GROUP,'-n',name+'-nic')
            content=base64.b64encode(render_proxy(nic['ipConfigurations'][0]['privateIPAddress']).encode()).decode()
            script=RELOAD_GUEST.replace('__CONTENT__',repr(content)).replace('__FINGERPRINT__',repr(readiness.EXPECTED[name][1]))
            invoke(name,script)
        return
    if args.issue_certificate:
        import socket,subprocess
        assert FRONTEND in {x[4][0] for x in socket.getaddrinfo(HOST,443,socket.AF_INET)},'A record not ready'
        ns=subprocess.run(['dig','+short','_acme-challenge.'+HOST,'NS'],capture_output=True,text=True,check=True).stdout
        assert {line.rstrip('.') for line in ns.splitlines()}==NAMESERVERS,'ACME NS delegation not ready'
        invoke('mainnet-observer-1','set -e\ncertbot certonly --manual --preferred-challenges dns --manual-auth-hook "/usr/local/sbin/oprail-acme-dns auth" --manual-cleanup-hook "/usr/local/sbin/oprail-acme-dns cleanup" --deploy-hook /etc/telcoin/acme/mainnet-deploy.sh --non-interactive --agree-tos --email arie@oprail.com --cert-name mainnet-rpc -d '+HOST+' '+CERT_ARGS+'\nsystemctl enable --now oprail-rpc-renew.timer\n')
        for name in readiness.EXPECTED:
            invoke(name,proxy_start_script())
        return
    for index,name in enumerate(readiness.EXPECTED):
        nic=readiness.az('network','nic','show','-g',readiness.GROUP,'-n',name+'-nic')
        private_ip=nic['ipConfigurations'][0]['privateIPAddress']
        payload={'leader':index==0,'files':{path:base64.b64encode(content.encode()).decode() for path,content in files(private_ip,index==0).items()}}
        invoke(name,GUEST.replace('__PAYLOAD__',repr(payload)))


if __name__=='__main__':main()
