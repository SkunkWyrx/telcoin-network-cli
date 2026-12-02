#!/usr/bin/env python3
"""Host-only launcher for already prepared identities. Invoked by systemd at activation."""
import hashlib
import json
import os
import re
from pathlib import Path
import subprocess
import urllib.request


def read_json(url, headers=None):
    with urllib.request.urlopen(urllib.request.Request(url, headers=headers or {}), timeout=30) as response:
        return json.load(response)


def main():
    assert Path('/etc/telcoin/mainnet-activation-approved').is_file(), 'Activation not authorized'
    config = json.loads(Path('/etc/telcoin/mainnet-runtime.json').read_text())
    release_dir = Path('/etc/telcoin/mainnet-releases/v1.0.0')
    release = json.loads((release_dir / 'release.json').read_text())
    assert config['image'] == release['image']
    assert release['chain_id'] == config['chain_id'] == 731
    assert release['commit'] == 'b70e685c1d88cdf3a9d2fdcd40431bbf0cab61a0'
    assert release['image'] == 'ghcr.io/telcoin-association/tn-mainnet@sha256:e9999772de1280988db1720ec9731aaa03a8af19b75ab8459fc20daecdb0a1f4'
    for name, expected in release['config_sha256'].items():
        assert hashlib.sha256((release_dir / name).read_bytes()).hexdigest() == expected
    assert hashlib.sha256(Path('/var/lib/telcoin/node-info.yaml').read_bytes()).hexdigest() == config['identity_sha256'] == release['identity_sha256']
    for name in ('db', 'consensus-db', 'static_files', 'node-keys'):
        assert os.path.ismount('/var/lib/telcoin/' + name), 'Required mount missing: ' + name
    for name in ('bls.kw', 'primary.seed', 'worker.seed'):
        assert Path('/var/lib/telcoin/node-keys', name).is_file(), 'Existing identity missing; refusing startup'
    # Retrieve this host's existing passphrase directly into memory. It is never
    # put in argv, Docker metadata, environment, a persistent file or tool output.
    token = read_json('http://169.254.169.254/metadata/identity/oauth2/token?api-version=2018-02-01&resource=https%3A%2F%2Fvault.azure.net', {'Metadata': 'true'})['access_token']
    assert config['vault'] == 'oprail-mainnet-keys'
    assert config['secret'] == {'mainnet-observer-1': 'observer-01-bls-passphrase', 'mainnet-observer-2': 'observer-02-bls-passphrase'}[config['node']]
    assert re.fullmatch('[a-f0-9]{32}', config['secret_version'])
    secret = read_json('https://' + config['vault'] + '.vault.azure.net/secrets/' + config['secret'] + '/' + config['secret_version'] + '?api-version=7.4', {'Authorization': 'Bearer ' + token})['value']
    assert secret and '\n' not in secret and '\r' not in secret
    args = ['docker', 'run', '--rm', '--pull=never', '--name', 'telcoin-observer', '--network', 'host',
            '--user', '0:0', '--cap-drop=ALL', '--security-opt=no-new-privileges', '--read-only',
            '--tmpfs', '/tmp:rw,nosuid,nodev,size=256m', '-i',
            # Azure maps the static public IP to a private NIC. Bind locally;
            # advertise the unchanged public endpoints from node-info.yaml.
            '--env', 'PRIMARY_LISTENER_MULTIADDR=/ip4/0.0.0.0/udp/49590/quic-v1',
            '--env', 'WORKER_LISTENER_MULTIADDR=/ip4/0.0.0.0/udp/49594/quic-v1']
    for name in ('', '/db', '/consensus-db', '/static_files', '/node-keys'):
        path = '/var/lib/telcoin' + name
        args += ['--mount', 'type=bind,src=' + path + ',dst=' + path + (',readonly' if name == '/node-keys' else '')]
    args += ['--mount', 'type=bind,src=/var/lib/telcoin/node-info.yaml,dst=/var/lib/telcoin/node-info.yaml,readonly',
             '--entrypoint', '/usr/local/bin/telcoin', config['image'], '--log.file.max-files', '0', 'node', '--chain', 'mainnet',
             '--datadir', '/var/lib/telcoin', '--bls-passphrase-source', 'stdin', '--http', '--http.addr',
             '0.0.0.0', '--http.port', '8545', '--http.api', 'eth,net,web3,rpc,debug,trace',
             '--ws', '--ws.addr', '0.0.0.0', '--ws.port', '8546', '--ws.api', 'eth,net,web3,rpc,debug,trace']
    args += ['--metrics','127.0.0.1:9101','--healthcheck','127.0.0.1:8080']
    process = subprocess.Popen(args, stdin=subprocess.PIPE)
    process.stdin.write((secret + '\n').encode())
    process.stdin.close()
    del secret
    return process.wait()


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception as error:
        # Avoid HTTP/credential payloads in the system journal.
        raise SystemExit('Prepared mainnet startup failed: ' + type(error).__name__)
