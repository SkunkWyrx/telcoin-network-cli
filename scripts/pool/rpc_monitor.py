#!/usr/bin/env python3
"""Sample the public Adiri RPC and publish stateful alert signals."""
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from health import rpc

PUBLIC = 'https://rpc-adiri.oprail.com'
PROFILE = Path('/etc/oprail-observers/adiri/pool.json')
CHAIN = 2017
STATE = Path('/var/lib/oprail-rpc-monitor/state.json')
RESOURCE = ('/subscriptions/8a149d4d-c52a-4432-929e-de754584e269'
            '/resourceGroups/oprail-observer-adiri/providers/Microsoft.Compute'
            '/virtualMachines/adiri-observer-runner')


def head(endpoint):
    if int(rpc(endpoint, 'eth_chainId'), 16) != CHAIN:
        raise ValueError('Unexpected chain ID')
    return int(rpc(endpoint, 'eth_blockNumber'), 16)


def native_ready():
    from fleet import Fleet
    from native_health import fetch
    config=json.loads(PROFILE.read_text())
    if config['network']!='adiri':raise ValueError('Adiri monitor requires its own profile')
    fleet=Fleet(config)
    policy=json.loads((Path(__file__).resolve().parents[2]/'infra/pool/adiri-native-health.json').read_text())
    healthy=[]
    for node in fleet.c['nodes']:
        try:
            nic=fleet.az('network','nic','show','-g',config['resource_group'],'-n',node['name']+'-nic')
            status=json.loads(fetch('http://'+nic['ipConfigurations'][0]['privateIPAddress']+':9090/status'))
            healthy.append(status.get('source')=='native-consensus' and status.get('ready') is True
                           and status.get('chain_id')==CHAIN and status.get('genesis_hash')==policy['genesis_hash']
                           and not status.get('sample_stale'))
        except Exception:healthy.append(False)
    return any(healthy)


def sample():
    try:
        head(PUBLIC)
    except Exception as error:
        logging.warning('Public Adiri RPC failed: %s', type(error).__name__)
        return {'OutageIncident': True}
    signals = {'OutageIncident': False}
    try:
        signals['LagIncident'] = not native_ready()
    except Exception as error:
        logging.warning('Native Adiri health unavailable: %s', type(error).__name__)
    return signals


def publish(metrics):
    args = urlencode({'api-version': '2018-02-01', 'resource': 'https://monitoring.azure.com/'})
    with urlopen(Request('http://169.254.169.254/metadata/identity/oauth2/token?' + args,
                         headers={'Metadata': 'true'}), timeout=8) as response:
        token = json.load(response)['access_token']
    timestamp = datetime.now(timezone.utc).isoformat()
    for name, value in metrics.items():
        payload = {'time': timestamp, 'data': {'baseData': {
            'metric': name, 'namespace': 'Oprail.AdiriRPC', 'dimNames': [],
            'series': [{'dimValues': [], 'min': value, 'max': value, 'sum': value, 'count': 1}],
        }}}
        request = Request('https://centralus.monitoring.azure.com' + RESOURCE + '/metrics',
                          data=json.dumps(payload).encode(),
                          headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
        with urlopen(request, timeout=8):
            pass


def main():
    now = datetime.now(timezone.utc).timestamp()
    previous = json.loads(STATE.read_text()) if STATE.exists() else {}
    streaks = previous.get('streaks', {}) if 0 < now - previous.get('time', 0) <= 90 else {}
    signals = sample()
    metrics = {}
    for name, bad in signals.items():
        streaks[name] = min(streaks.get(name, 0) + 1, 3) if bad else 0
        metrics[name] = int(streaks[name] >= 3)
    for name in set(streaks) - signals.keys():
        del streaks[name]
    temporary = STATE.with_suffix('.tmp')
    temporary.write_text(json.dumps({'time': now, 'streaks': streaks}))
    temporary.replace(STATE)
    publish(metrics)
    print(json.dumps(metrics))


if __name__ == '__main__':
    main()
