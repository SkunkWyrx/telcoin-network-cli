import copy
import importlib.util
import ipaddress
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
with patch.object(sys,'path',[str(ROOT/'scripts/mainnet'),*sys.path]):
    spec=importlib.util.spec_from_file_location('mainnet_firewall',ROOT/'scripts/mainnet/rpc-firewall.py')
    firewall=importlib.util.module_from_spec(spec);spec.loader.exec_module(firewall)
POLICY=json.loads((ROOT/'infra/pool/mainnet-rpc-access.json').read_text())


def decision(rules,source,destination=firewall.FRONTEND,port=443):
    for rule in sorted(rules,key=lambda r:r['properties']['priority']):
        p=rule['properties']
        if str(port)!=p['destinationPortRange']:continue
        dest=p['destinationAddressPrefix']
        if dest!='*' and ipaddress.ip_address(destination) not in ipaddress.ip_network(dest):continue
        prefixes=p.get('sourceAddressPrefixes') or [p['sourceAddressPrefix']]
        if any(prefix=='*' or ipaddress.ip_address(source) in ipaddress.ip_network(prefix) for prefix in prefixes):return p['access']
    return 'default'


class MainnetFirewallTests(unittest.TestCase):
    def test_all_supplied_addresses_and_operator_are_allowed_only_at_shared_frontend(self):
        rules=firewall.rules(POLICY,'8.8.4.4')
        supplied=[ip for addresses in POLICY['services'].values() for ip in addresses]
        self.assertEqual(len(set(supplied)),50)
        for address in supplied+['8.8.4.4']:
            with self.subTest(address=address):
                self.assertEqual(decision(rules,address),'Allow')
                self.assertEqual(decision(rules,address,'172.202.91.52'),'Deny')

    def test_unlisted_public_azure_and_private_sources_are_denied(self):
        rules=firewall.rules(POLICY,'8.8.4.4')
        for source in ('8.8.8.8','20.1.1.1','10.51.0.4','10.53.10.4'):
            self.assertEqual(decision(rules,source),'Deny')
        for source in ('10.53.0.4','10.53.1.254','10.54.0.4'):
            self.assertEqual(decision(rules,source),'Allow')
        self.assertLess(firewall.MANAGED['Observer-HTTPS-Deny'],65000)

    def test_broad_or_invalid_inputs_are_rejected(self):
        for value in ('0.0.0.0/0','10.0.0.1','AzureCloud','Internet','2001:db8::1'):
            with self.subTest(value=value),self.assertRaises(ValueError):firewall.rules(POLICY,value)
        policy=copy.deepcopy(POLICY);policy['private_source_cidrs']=['0.0.0.0/0']
        with self.assertRaises(ValueError):firewall.rules(policy)

    def test_omitting_operator_does_not_delete_or_replace_its_rule(self):
        self.assertNotIn('Observer-HTTPS-Operator',[r['name'] for r in firewall.rules(POLICY)])

    def test_other_resource_groups_are_rejected(self):
        with self.assertRaises(ValueError):
            firewall.scoped(firewall.SCOPE.replace('mainnet','adiri')+'/providers/Microsoft.Network/networkInterfaces/nic','networkInterfaces')

    def test_api_representation_normalizes_single_and_plural_sources(self):
        rule=next(r for r in firewall.rules(POLICY,'8.8.4.4') if r['name']=='Observer-HTTPS-Operator')
        other=copy.deepcopy(rule['properties']);other['sourceAddressPrefixes']=[other.pop('sourceAddressPrefix')]
        self.assertEqual(firewall.properties(rule),firewall.properties(other))

    def test_earlier_broad_rule_cannot_silently_bypass_allowlist(self):
        rule={'name':'Legacy','priority':100,'direction':'Inbound','access':'Allow','protocol':'Tcp','destinationPortRange':'*'}
        with self.assertRaisesRegex(ValueError,'bypass'):firewall.validate_existing({'securityRules':[rule]})
        rule['destinationPortRange']='22'
        firewall.validate_existing({'securityRules':[rule]})
        rule['destinationPortRange']='443';rule['protocol']='Udp'
        firewall.validate_existing({'securityRules':[rule]})

    def test_telexplorer_rule_is_preserved_only_for_verified_nat_source(self):
        rule={'name':'TelExplorer-Mainnet-RPC','properties':dict(priority=117,direction='Inbound',
            access='Allow',protocol='Tcp',sourcePortRange='*',destinationPortRange='443',
            destinationAddressPrefix=firewall.FRONTEND+'/32',sourceAddressPrefix='8.8.8.8/32')}
        with patch.object(firewall.readiness,'az',return_value={'ipAddress':'8.8.8.8'}):
            firewall.validate_existing({'securityRules':[rule]})
            for key,value in [('sourceAddressPrefix','8.8.4.4/32'),('sourceAddressPrefix','8.8.8.0/24'),
                              ('destinationAddressPrefix','*'),('destinationPortRange','*'),
                              ('protocol','*'),('priority',100)]:
                changed=copy.deepcopy(rule);changed['properties'][key]=value
                with self.subTest(key=key),self.assertRaises(ValueError):
                    firewall.validate_existing({'securityRules':[changed]})

    def test_preserved_operator_rule_must_remain_exactly_one_public_host(self):
        rule=next(r for r in firewall.rules(POLICY,'8.8.4.4') if r['name']=='Observer-HTTPS-Operator')
        firewall.validate_existing({'securityRules':[rule]})
        rule['properties']['sourceAddressPrefix']='8.8.4.0/24'
        with self.assertRaisesRegex(ValueError,'single /32'):firewall.validate_existing({'securityRules':[rule]})


if __name__=='__main__':unittest.main()
