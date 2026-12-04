#!/usr/bin/env python3
"""Restrict mainnet HTTPS at its backend NSGs; never change VMs or start services."""
import argparse
import ipaddress
import json
from pathlib import Path
import readiness

ROOT = Path(__file__).resolve().parents[2]
SCOPE = f'/subscriptions/{readiness.SUBSCRIPTION}/resourceGroups/{readiness.GROUP}'
FRONTEND = '172.202.58.13'
MANAGED = {'Observer-HTTPS-Private':113, 'Observer-HTTPS-Operator':114,
           'Observer-Public-HTTPS':118, 'Observer-HTTPS-Deny':121}


def host_cidr(value):
    address = ipaddress.IPv4Address(value)
    if not address.is_global: raise ValueError('Expected a public IPv4 host address')
    return str(address)+'/32'


def rules(policy, operator_ip=None):
    external = sorted({host_cidr(ip) for values in policy['services'].values() for ip in values})
    if not external: raise ValueError('Partner allowlist is empty')
    private = []
    for value in policy['private_source_cidrs']:
        network = ipaddress.IPv4Network(value)
        if not any(network.subnet_of(ipaddress.IPv4Network(block)) for block in ('10.0.0.0/8','172.16.0.0/12','192.168.0.0/16')):
            raise ValueError('Private sources must be RFC1918 networks')
        private.append(str(network))
    if not private: raise ValueError('Private subnet allowlist is empty')
    def rule(name, sources, access='Allow'):
        return {'name':name, 'properties':{'priority':MANAGED[name], 'direction':'Inbound',
            'access':access, 'protocol':'Tcp', 'sourcePortRange':'*', 'destinationPortRange':'443',
            'destinationAddressPrefix':FRONTEND+'/32' if access=='Allow' else '*',
            ('sourceAddressPrefix' if len(sources)==1 else 'sourceAddressPrefixes'):sources[0] if len(sources)==1 else sources}}
    result = [rule('Observer-HTTPS-Private',private)]
    if operator_ip: result.append(rule('Observer-HTTPS-Operator',[host_cidr(operator_ip)]))
    # Add the explicit deny before replacing the old Internet allow. This also
    # overrides Azure's default AllowVNetInBound for unlisted private sources.
    result += [rule('Observer-HTTPS-Deny',['*'],'Deny'), rule('Observer-Public-HTTPS',external)]
    return result


def scoped(resource_id, kind):
    prefix = SCOPE+'/providers/Microsoft.Network/'+kind+'/'
    if not resource_id.lower().startswith(prefix.lower()):
        raise ValueError('Resource is outside the mainnet scope: '+kind)
    return resource_id


def targets():
    lb = readiness.az('network','lb','show','-g',readiness.GROUP,'-n','mainnet-observers-public')
    frontend = readiness.az('network','public-ip','show','-g',readiness.GROUP,'-n','mainnet-observers-public-ip')
    if frontend['ipAddress'] != FRONTEND: raise ValueError('Unexpected frontend IP')
    attached = {f['id'].lower() for f in lb['frontendIPConfigurations'] if (f.get('publicIPAddress') or {}).get('id','').lower()==frontend['id'].lower()}
    https = [r for r in lb['loadBalancingRules'] if r['frontendPort']==443 and r.get('enableFloatingIP') and r['frontendIPConfiguration']['id'].lower() in attached]
    if len(https)!=1: raise ValueError('Expected one floating-IP HTTPS rule')
    pool_id = https[0]['backendAddressPool']['id']
    pool = next(p for p in lb['backendAddressPools'] if p['id'].lower()==pool_id.lower())
    configurations = {entry['id'] for entry in pool.get('backendIPConfigurations',[])}
    configurations.update(entry['networkInterfaceIPConfiguration']['id'] for entry in pool.get('loadBalancerBackendAddresses',[]) if entry.get('networkInterfaceIPConfiguration'))
    nsgs = set()
    for config in configurations:
        nic_id = scoped(config.rsplit('/ipConfigurations/',1)[0], 'networkInterfaces')
        nic = readiness.az('network','nic','show','--ids',nic_id)
        vm = nic.get('virtualMachine',{}).get('id','')
        if not vm.lower().startswith((SCOPE+'/providers/Microsoft.Compute/virtualMachines/mainnet-observer-').lower()):
            raise ValueError('Unexpected VM in the mainnet backend pool')
        nsgs.add(scoped(nic['networkSecurityGroup']['id'],'networkSecurityGroups'))
    if not nsgs: raise ValueError('No mainnet backend NSGs found')
    return sorted(nsgs)


def properties(rule):
    p=rule.get('properties',rule)
    return {key:p.get(key) for key in ('priority','direction','access','protocol','sourcePortRange',
        'destinationPortRange','destinationAddressPrefix')} | {
        'sources':sorted(p.get('sourceAddressPrefixes') or [p.get('sourceAddressPrefix')])}


def validate_existing(nsg, replace_operator=False):
    for existing in nsg['securityRules']:
        p=existing.get('properties',existing)
        if p['priority'] in MANAGED.values() and existing['name'] not in MANAGED:
            raise ValueError('Reserved priority belongs to another rule: '+existing['name'])
        if existing['name']=='TelExplorer-Mainnet-RPC':
            # This rule is owned by TelExplorer CI, not the observer partner policy.
            # Verify its single source against the actual dedicated NAT public IP.
            source=readiness.az('network','public-ip','show','-g','telcoin-network-mainnet',
                                '-n','telexplorer-mainnet-egress')['ipAddress']
            expected={'properties':dict(priority=117,direction='Inbound',access='Allow',protocol='Tcp',
                sourcePortRange='*',destinationPortRange='443',destinationAddressPrefix=FRONTEND+'/32',
                sourceAddressPrefix=host_cidr(source))}
            if properties(existing)!=properties(expected):
                raise ValueError('TelExplorer RPC rule does not match its dedicated mainnet egress')
            continue
        if existing['name']=='Observer-HTTPS-Operator' and not replace_operator:
            sources=properties(existing)['sources']
            if len(sources)!=1 or not sources[0].endswith('/32'):
                raise ValueError('Existing operator rule is not a single /32')
            expected={'name':existing['name'],'properties':dict(priority=114,direction='Inbound',access='Allow',protocol='Tcp',sourcePortRange='*',destinationPortRange='443',destinationAddressPrefix=FRONTEND+'/32',sourceAddressPrefix=host_cidr(sources[0][:-3]))}
            if properties(existing)!=properties(expected):raise ValueError('Existing operator rule is broader than expected')
        if existing['name'] in MANAGED or p['priority']>=121 or p['direction']!='Inbound' or p['access']!='Allow' or p['protocol'].lower() not in ('tcp','*'):continue
        ports=p.get('destinationPortRanges') or [p.get('destinationPortRange')]
        def includes_https(port):
            if port=='*':return True
            first,_,last=port.partition('-')
            return int(first)<=443<=int(last or first)
        if any(includes_https(port) for port in ports):
            raise ValueError('An unmanaged earlier HTTPS allow would bypass the policy: '+existing['name'])


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--operator-ip',help='Replace the operator rule with this single public IPv4 address; omitted preserves the existing rule')
    args=parser.parse_args()
    policy=json.loads((ROOT/'infra/pool/mainnet-rpc-access.json').read_text())
    desired=rules(policy,args.operator_ip)
    groups=targets()
    before={group:readiness.az('network','nsg','show','--ids',group) for group in groups}
    for group,nsg in before.items():
        validate_existing(nsg,bool(args.operator_ip))
    print(json.dumps({'backend_nsgs':[g.rsplit('/',1)[-1] for g in groups], 'rules':desired,
                     'operator_rule':'replace' if args.operator_ip else 'preserve existing'},indent=2),flush=True)
    if not args.apply:return
    # Never publish the operator's personal IP to source control.
    backup=ROOT/'.mainnet-preparation/rpc-firewall-before.json'
    backup.parent.mkdir(exist_ok=True)
    if not backup.exists():
        with backup.open('x') as file: file.write(json.dumps(before,indent=2)+'\n')
        backup.chmod(0o600)
    for group in groups:
        for desired_rule in desired:
            readiness.az('rest','--method','put','--url','https://management.azure.com'+group+'/securityRules/'+desired_rule['name']+'?api-version=2024-05-01',
                         '--body',json.dumps({'properties':desired_rule['properties']}))
        after=readiness.az('network','nsg','show','--ids',group)
        actual={r['name']:r for r in after['securityRules']}
        for wanted in desired:
            if properties(actual[wanted['name']])!=properties(wanted): raise RuntimeError('Firewall verification failed')
        for old in before[group]['securityRules']:
            if old['name'] not in {r['name'] for r in desired} and actual.get(old['name'])!=old:
                # ETags can change while the actual unchanged rule properties remain identical.
                current=dict(actual.get(old['name'],{})); previous=dict(old)
                current.pop('etag',None);previous.pop('etag',None)
                if current!=previous: raise RuntimeError('An unrelated rule changed: '+old['name'])
        print(group.rsplit('/',1)[-1]+': HTTPS allowlist verified; unrelated rules preserved',flush=True)


if __name__=='__main__':main()
