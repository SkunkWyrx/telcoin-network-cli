# Mainnet bootstrap and fresh database upgrades

## Mainnet inputs

Telcoin documents chain ID 731 (`0x2db`) for mainnet and 2017 (`0x7e1`) for Adiri.
Mainnet builds omit the `adiri` feature and run with `--chain mainnet`. Observer
role comes from committee membership. Each new VM generates its own observer
keys. The generic VM path keeps keys on the OS disk. The identity-preserving
pre-genesis mainnet preparation below instead stores keys on the consensus SSD.

Original bootstrap sources checked on November 21, 2026; the ceremony audit below
was refreshed December 2, 2026:

- https://docs.telcoin.network/evm-compatibility.html
- https://docs.telcoin.network/getting-started/installing-a-release.html
- https://docs.telcoin.network/getting-started/hardware-requirements.html
- https://docs.telcoin.network/getting-started/public-rpc-nodes.html

On December 2, Telcoin published [v1.0.0](https://github.com/Telcoin-Association/telcoin-network/releases/tag/v1.0.0), commit
`b70e685c1d88cdf3a9d2fdcd40431bbf0cab61a0`, with no Adiri Cargo features.
The prepared hosts use the official signature-verified image directly, pinned to
`ghcr.io/telcoin-association/tn-mainnet@sha256:e9999772de1280988db1720ec9731aaa03a8af19b75ab8459fc20daecdb0a1f4`.
They do not use the generic key-generating entrypoint or a mutable `latest` tag.
Both hosts passed an offline v1.0.0 passphrase/key proof on private RAM copies,
reproducing the original public identities. Signed genesis/committee/parameters
files are staged under `/etc/telcoin/mainnet-releases/v1.0.0`.
The original preparation metadata still records the older offline key-generation
tool intentionally; it is provenance, not the selected runtime version.

Mainnet health uses committee-authenticated native consensus progress, with no
external RPC oracle. `infra/pool/mainnet.json` defines the separate resource group
`oprail-observer-mainnet`, registry, VNet (`10.54.0.0/16`), private load balancer,
and API network (`10.53.0.0/16`). Check address ranges before peering.

## December 2 genesis: the two existing OpRail observers

Status updated December 2, 2026: **both existing observers have been explicitly
activated, one at a time, using v1.0.0 and their original ceremony identities.**
The shared HTTPS endpoint responds on chain 731. Initial activation exposed an
Azure NAT listener issue, fixed by the local primary/worker listener overrides
below; node-info files and keys were preserved. Observer 1 had 12 failed startup
retries before that fix, with no additional restart observed afterward; observer 2
started with the fix. Both nodes now pass native consensus readiness. EVM block height 2 alone did
not establish consensus sync: consensus outputs can advance without EVM blocks.
Use runtime diagnostics for current consensus progress and peer health.
Mainnet management, independent alerting and operations automation are still
separate work; live RPC service does not imply those systems are deployed.

| Resource | Prepared value |
| --- | --- |
| Resource group | `oprail-observer-mainnet`, Central US |
| Node 1 | `mainnet-observer-1`, P2P IP `172.202.91.52` |
| Node 2 | `mainnet-observer-2`, P2P IP `20.9.67.253` |
| Each VM | D4s_v6, 4 vCPU / 16 GiB RAM |
| Each node's data disks | Two 50 GiB Premium SSD v2 disks, 5,000 IOPS / 125 MB/s each |
| Public RPC load-balancer IP | `172.202.58.13` |
| Canonical public RPC name | `rpc.oprail.com`, A record verified at `172.202.58.13` |
| Service state | Both observers and HTTPS sidecars running; explicit activation markers present |
| Identity custody | Persistent consensus SSD, matching public exports, enabled per-node Key Vault passphrase/identity backups |

**The mainnet consensus SSD also contains private identity material.** Treat its
snapshots as sensitive. Do not format or wipe that disk, or use generic snapshot
cloning/fresh-key replacement for these identity-pinned nodes. Any fresh-database
maintenance must preserve the identity directory and locked P2P IPs.

The December 1 audit found missing vTPM. The December 2 preparation upgrades
these same Gen2 VMs in place to Trusted Launch, Secure Boot and vTPM, keeping
their disks/IPs/keys. Temporary OS snapshots named `*-pre-tpm-20261202` provide
pre-change recovery; their `expires` tag is an operator cleanup date, not an
Azure automatic deletion policy. Verify the final audit before marking this gate
complete. See https://learn.microsoft.com/azure/virtual-machines/trusted-launch-existing-vm?tabs=cli .

Both nodes passed mount, private-key permission, clock, swap, auto-growth and
Telcoin kernel-mitigation checks. Their public identity fingerprints still match
the public YAML files exported for the ceremony. VM and key preparation lives in
PR #9; merge it so its verification/recovery tooling is available from `main`:
https://github.com/SkunkWyrx/telcoin-network-cli/pull/9 .

The current D4s_v6 / 50 GiB allocation is a cost-controlled starting profile, not a
validated public-mainnet capacity result. Telcoin's published mainnet public-RPC
minimum is 8 vCPU / 16 GB, with 2 TB observer storage guidance. Initial private
sync and public production capacity are separate acceptance steps. See
https://run.telcoin.network/mainnet-node-requirements.pdf .

### Before activation: one read-only preflight command

From the repository root, authenticated to the Pay-As-You-Go subscription. This
prepared-state audit expects masked services; **after activation use the runtime
diagnostic command below instead**:

```bash
python3 scripts/mainnet/readiness.py --output /tmp/oprail-mainnet-readiness.json
```

Exit code 0 and `hosts_prepared=true` mean the pre-genesis host checks passed.
**They do not mean the node runtime or public endpoint is live.** The report
always keeps `launch_ready=false`: release/config provenance and public-service
acceptance require the separate activation procedure. The command never starts
services, regenerates keys, opens private key files, or retrieves secret values.
Azure Run Command supplies read-only guest checks; SSH remains closed.

The public handoff archive already exists locally at
`.mainnet-preparation/oprail-mainnet-observer-node-info.zip`, containing only
`oprail-prod-observer-01-node-info.yaml` and `oprail-prod-observer-02-node-info.yaml`.
Confirm Grant has these exact identities/IPs. Retain the deletion-locked P2P IPs
and keys after the ceremony. Do not regenerate them, rerun a generic fresh-node
installer, or use `bootstrap.py` against this nonempty resource group.

### Ceremony inputs and launch order

1. Confirm Grant authorizes joining after genesis and verify the trusted ceremony
   genesis hash and chain ID **731 / `0x2db`**. v1.0.0 signed configuration
   and runtime verification are already staged. Its `--chain mainnet` uses the
   bundled mainnet genesis and bootstrap servers. Do not substitute an Adiri
   build or the old offline key-generation image.
2. Run the read-only preflight below. The in-place startup tooling is installed
   under `/usr/local/sbin/telcoin-start-prepared` and a vendor systemd unit; the
   existing unit remains masked. A second gate requires
   `/etc/telcoin/mainnet-activation-approved`, which does not exist before launch.
   No keys, node-info YAML or preparation metadata are rewritten. Startup reads
   this node's original pinned Key Vault passphrase version into memory, passes
   it over stdin, and mounts the existing key directory read-only. Missing keys
   or mounts fail startup instead of triggering key generation. Logs go to
   journald rather than the read-only container filesystem. The Docker launcher
   sets `PRIMARY_LISTENER_MULTIADDR=/ip4/0.0.0.0/udp/49590/quic-v1` and
   `WORKER_LISTENER_MULTIADDR=/ip4/0.0.0.0/udp/49594/quic-v1`. Azure assigns the
   private NIC address locally; the static public peer IP is a NAT mapping.
   These local listener overrides preserve the advertised public endpoints in
   the original node-info file. Without them v1.0.0 defaults to binding the
   advertised public IP and exits with `Cannot assign requested address`.
3. Activate node 1 privately and verify its identity is unchanged, it unlocks its
   existing keys, serves chain 731, and has the ceremony's genesis hash. Activate
   node 2 in place and perform the same checks. Verify each follows consensus and
   verify advancing native consensus progress and strict readiness.
4. For public RPC, configure DNS to the **load-balancer IP**, issue/sync the
   matching certificate, install proxy/readiness rules, rate-limit/API-key policy
   and mainnet monitoring. For the proposed name, the A record is `rpc` ->
   `172.202.58.13`. DNS and TLS for `rpc.oprail.com` are now prepared;
   `rpc-mainnet.oprail.com` is not used. Test each backend separately before accepting public traffic. The
   mainnet management/monitoring runtime and operations runner are also still
   required; Adiri's hardcoded monitoring scope does not cover mainnet.
5. Once both observers are synced and serving correctly, configure the mainnet
   operations runner and its restricted SSH/identity access, then enable mainnet
   operations/backups. Perform the first two-node snapshot proof while the other
   node serves RPC. Follow `infra/management/on-demand-runner.md`, mainnet section.

Public DNS/TLS is not required just to follow genesis privately. Keep public
service acceptance distinct from initial network participation. Do not enable
mainnet automation solely because the hosts pass preflight.

### Mainnet HTTPS source allowlist

`rpc.oprail.com:443` is restricted at both backend NSGs. The approved partner
addresses and deployment VPN are recorded by service in
`infra/pool/mainnet-rpc-access.json` (40 public IPv4 hosts). The operator's current
public IPv4 is a separate Azure-only `/32` rule and is not committed to Git.
The separately managed `TelExplorer-Mainnet-RPC` rule is also preserved: it must
remain one public `/32`, TCP 443, priority 117, and target only the shared frontend.
The December 2 expansion adds Grant's nine validator/client IPs to HTTPS ingress;
Internet egress was already permitted and required no rule change. Adding ingress
IP rules does not configure transaction-forwarding destinations. Validators must
advertise reachable JSON-RPC endpoints, or operators must configure verified
HTTP(S) targets with the binary's `--forward-txs` option. Request rate limits remain
disabled under the existing dated policy; the 1 MiB body limit and 60-second
upstream timeout remain.


Allowed private sources are the planned API/indexer subnet `10.53.0.0/23` and
observer subnet `10.54.0.0/24`. All other TCP 443 sources are explicitly denied,
including unlisted private sources that Azure's default VNet rule would otherwise
allow. Allows target only the shared floating frontend `172.202.58.13/32`, not
individual observer IPs. P2P UDP 49590/49594, Azure probe ports, and existing
private/raw-RPC restrictions are preserved. No `AzureCloud` blanket allow is used.

Preview or reapply the policy to every current public-backend NSG:

```bash
python3 scripts/mainnet/rpc-firewall.py
python3 scripts/mainnet/rpc-firewall.py --apply
```

When the operator's ISP changes their address, obtain their actual current public
IPv4 and replace only that host entry:

```bash
python3 scripts/mainnet/rpc-firewall.py --operator-ip YOUR_PUBLIC_IPV4 --apply
```

Omitting `--operator-ip` preserves the existing operator rule. The script refuses
broader operator entries and earlier unmanaged HTTPS allow rules. It discovers
backend NICs from this mainnet load balancer, checks their mainnet ownership, and
updates only its four HTTPS rules. No VM, disk, key, TLS or observer restart is
involved. HTTPS preparation reapplies this policy before starting proxies. Changes
to the partner list should update the JSON policy and reapply it.

**The future indexer still needs network connectivity.** There are currently no
mainnet VNet peerings, and the planned mainnet API VNet is not deployed. Private
CIDR firewall entries alone do not establish routing. An indexer using the public
RPC name may appear under its NAT/public outbound IP; provision a fixed egress
address and add it explicitly, or establish a private network path and test its
actual source. Do not substitute a subscription-wide or all-Azure IP allowance.

Azure Network Watcher configuration diagnostics verified the operator, partner,
VPN and planned private-source allows on both NICs, plus unlisted-source denies,
public raw-RPC denial, and preserved P2P/probe allows. With observers stopped,
public RPC response testing remains a post-genesis acceptance step.

### Commands for the prepared v1.0.0 hosts

The staging commands below were applied before the December 2 activation. They
never start observers, and their default without `--apply` is a preview. Do not
rerun dormant-runtime preparation on active nodes: it deliberately requires a
masked service and absent activation marker. Use the explicit reload mode for
proxy-only configuration changes:

```bash
python3 scripts/mainnet/stage-release.py --apply
python3 scripts/mainnet/prepare-runtime.py --apply
python3 scripts/mainnet/prepare-public-rpc.py --apply
```

GoDaddy DNS is verified on December 2 (TTL 600): A `rpc` -> `172.202.58.13`, plus four NS records at
`_acme-challenge.rpc` -> `ns1-09.azure-dns.com`, `ns2-09.azure-dns.net`,
`ns3-09.azure-dns.org`, `ns4-09.azure-dns.info`. Keep the domain's root nameservers
unchanged. The challenge zone is in `oprail-observer-mainnet`. Certificate material
is stored separately from identities in `oprail-mainnet-rpc-tls`.

The certificate was issued and installed on both proxies on December 2; it
expires March 2, 2027. The renewal dry-run passed. Renewal runs on observer 1 and
both hosts synchronize from the dedicated TLS vault. The command below performs
issuance/installation and enables renewal/synchronization timers. It starts sidecars only;
observer units stay masked. The load balancer deliberately sees unhealthy
backends while local mainnet RPC is absent:

```bash
python3 scripts/mainnet/prepare-public-rpc.py --apply --issue-certificate
```

**Only after the genesis event and explicit launch authorization**, activate one
existing node at a time (both current nodes are already activated):

```bash
python3 scripts/mainnet/activate.py --node mainnet-observer-1 --apply
# Verify native consensus progress before proceeding:
python3 scripts/mainnet/activate.py --node mainnet-observer-2 --apply
```

Without `--apply`, activation performs no changes. It refuses failed host checks,
missing runtime files or an existing authorization marker. It writes the marker,
unmasks/enables the prepared service and starts it without recreating identities,
VMs or disks. An activation marker left after a failed start requires inspection.
The approved genesis hash is pinned in `infra/pool/mainnet-native-health.json`.

Inspect logs through Azure Run Command (SSH remains closed):

```bash
az vm run-command invoke -g oprail-observer-mainnet -n mainnet-observer-1 \
  --command-id RunShellScript \
  --scripts 'journalctl -u telcoin-observer --no-pager -n 100'
```

If startup is wrong, stop the service gracefully rather than powering off:

```bash
az vm run-command invoke -g oprail-observer-mainnet -n mainnet-observer-1 \
  --command-id RunShellScript --scripts 'systemctl stop telcoin-observer'
```

Do not wipe databases or regenerate identity keys as a troubleshooting step.
Renewal runs twice daily on observer 1; both nodes pull updated TLS material every
30 minutes. Mainnet request-rate limits are **temporarily disabled as of December 2, 2026**
for onboarding, at the operator's request. The dated note and switch are in
`infra/pool/mainnet-rpc-proxy.json`; there is no automatic expiry. Source-IP
firewall restrictions, the 1 MiB request-body cap, and 60-second upstream read
timeout remain. Adiri retains its existing rate limits. To restore mainnet's
30 requests/sec/IP (burst 60) and 200 requests/sec/backend (burst 400), set
`rate_limits_enabled` to `true`, then gracefully reload only the proxies:

```bash
python3 scripts/mainnet/prepare-public-rpc.py --apply --reload-config
```

This validates NGINX configuration, restores the previous file if reload fails,
and preserves the observer process state and original identity. It does not
restart or activate observers. API-key tiers and independent mainnet alerting
require separate provisioning; Adiri credentials/alerts are not reused
automatically.

### Native consensus readiness and last-observer availability

Mainnet no longer queries `rpc.telcoin.network` for activation, readiness or
runtime diagnostics. Adiri's existing comparison remains unchanged.

The observer listens for metrics on `127.0.0.1:9101` and core network health on
`127.0.0.1:8080`; neither is publicly exposed. The private readiness sidecar on
9090 reads these plus local RPC chain/genesis checks. Its strict rule requires:

- `/health/network` succeeds and observer mode equals 1.
- A positive authenticated consensus tip has actually increased within 60 seconds.
  A static tip, including zero on a fresh node, never proves readiness.
- Consensus sync distance is at most **50 consensus outputs**, configurable in
  `infra/pool/mainnet-native-health.json`. This is not an EVM block threshold.
- Metrics are complete, finite and internally consistent; local chain 731 and the
  pinned genesis match. Samples expire after 20 seconds.

Polling is every 5 seconds. Admission requires 3 good samples; normal removal
requires 2 bad samples. Missing/invalid metrics, wrong role or RPC failure removes
strict readiness immediately. `/status` always returns its JSON with HTTP 200;
`/readyz` returns 200 only for strict readiness. `eth_syncing` is not used.

Observer 1 coordinates private peer status. All strictly ready nodes are selected.
If none qualify, it selects the responsive correct-chain node with the highest
executed consensus height, then EVM height and node name as deterministic ties.
This node serves **degraded**, rather than claiming to be synced. Selection
handoffs overlap for 30 seconds so Azure can probe the replacement before retiring
the previous selection. Drained nodes and nodes with wrong chain/genesis or a known
wrong role cannot serve. No policy can serve traffic if every RPC process is down.

The public NGINX probe on 19091 forwards to `/public-readyz`, which reflects this
serving decision, separately from strict sync readiness. If the coordinator becomes
unreachable or its view expires, a locally responsive valid node remains available
in degraded mode; a partition can therefore leave multiple degraded nodes serving.
Selection/degraded transitions are logged and included in JSON. Independent
mainnet email alerts and management automation still need separate deployment.

Read-only diagnostics (no external reference flags):

```bash
python3 scripts/mainnet/readiness.py --runtime \
  --output /tmp/oprail-mainnet-runtime-check.json
```

`runtime_verified=true` requires both hosts to pass strict native checks; degraded
public availability does not satisfy that gate. For an official installer using
`telcoin.service`, add `--service-unit telcoin.service`.

The initial migration was applied sequentially with a healthy serving-peer guard:

```bash
python3 scripts/mainnet/roll-native-health.py --node mainnet-observer-1 --apply --allow-legacy-keeper
python3 scripts/mainnet/roll-native-health.py --node mainnet-observer-2 --apply
```

The legacy allowance is only for observer 1 during initial migration. Each command
rechecks its serving peer before restart, drains only its target, preserves keys
and metadata, waits for native readiness and public selection, and rolls back
runtime files on failure. Do not run both commands concurrently.

Live acceptance on December 2 temporarily blocked only loopback metrics
collection on both hosts for 70 seconds, with independent timed cleanup. Both
strict checks failed as intended; observer 1 alone remained publicly selected as
a degraded responder. Public RPC polls continued without failures, then both
nodes recovered strict readiness. Node processes and P2P were not stopped in
this drill. Unit tests separately cover all-behind consensus-distance selection.

| Symptom | First path |
| --- | --- |
| `masked` / no runtime configuration before activation | Expected prepared state. Complete the verified in-place activation; do not regenerate identities. |
| Identity/IP fingerprint mismatch | Stop activation. Compare the ceremony public exports and locked IPs. Recover the original identity from its protected backup instead of generating a replacement. |
| `TPM device is unavailable` | Check Azure Trusted Launch/vTPM configuration and guest `/dev/tpmrm0`. Preserve existing identity files; complete the reviewed security upgrade before activation. |
| Key/passphrase unlock failure | Stop retries that might replace files. Check the node's own vault access and matching backup/secret versions on-host; do not print passphrases or private seeds. |
| `Cannot assign requested address (os error 99)` at P2P startup | Verify the launcher provides the primary/worker wildcard listener overrides above. Keep the original public advertised addresses and keys. Do not add the node public IP to the NIC or regenerate identities. |
| RPC unavailable after activation | Check the selected service unit, required mounts, disk free space, image-pull/auth status and its journal. Keep public readiness disabled until repaired. |
| Chain ID `2017` instead of `731` | Wrong runtime/configuration. Stop mainnet exposure and correct the verified inputs. |
| Genesis hash mismatch | Wrong ceremony bundle/network; stop before advertising or serving the node. |
| Height not advancing / lag growing | Check QUIC 49590/49594 UDP in both Azure and host firewall, advertised static IPs, clocks, bootstrap/trusted-peer configuration and consensus/epoch progress in logs. |
| `eth_syncing=false` but consensus distance grows | Treat it as behind. Inspect native metrics and follow-progress logs. |
| Backend healthy privately but public RPC fails | Check DNS -> frontend IP, certificate SAN/expiry, proxy service, frontend/probe NSG rules and backend membership. |
| Backup refuses to run with one healthy node | Intended production safeguard. Restore the peer before taking the last source offline. |

For support, share the public-only readiness JSON, versions, relevant reviewed
service logs, chain/genesis hashes and peer/bootstrap symptoms. Keep private keys,
network seeds, passphrases and Key Vault secret values out of support messages.

## Deploy an initial observer into a new, empty resource group

Copy `infra/pool/mainnet-node.env.example` to a private local environment file
such as `.env.observer-mainnet-1`. Set the administrator CIDR, SSH key paths and a
unique BLS passphrase. The sample uses D4s_v6; the network profile starts two
50 GiB Premium SSD v2 disks with automatic growth. Telcoin's public RPC sizing guidance is larger,
including at least 2 TB storage. Choose capacity and performance for the expected
mainnet load before deploying publicly.

Preview after selecting the mainnet release:

```bash
python3 scripts/pool/bootstrap.py \
  --config infra/pool/mainnet.json \
  --env-file .env.observer-mainnet-1 \
  --release-tag "$MAINNET_RELEASE_TAG"
```

Add `--apply` to build the network-specific digest-pinned image, create isolated
networking and provision exactly one observer with blank disks. The script waits
for strict native consensus readiness before promoting the image. Resource groups
must be empty at bootstrap. Existing observer inventories are rejected.

The verified runtime profile is saved under
`.observer-state/mainnet/mainnet/bootstrap-profile.json`. Use that profile for
subsequent CLI operations or install it at
`/etc/oprail-observers/mainnet/pool.json` on the trusted operations runner. Preserve
the runtime state directory when moving control to a runner. The generated image
and inventory files are operational state, excluded from Git.

If bootstrap fails after provisioning, inspect the recorded resources and node
inventory before proceeding. It refuses to redeploy over an existing VM. A
provisioned node that times out during sync remains recorded for inspection.

Bootstrap exposes RPC through the private load balancer. Public HTTPS requires a
mainnet-specific public load balancer, certificate issuer and hostname setup;
Adiri's DNS zones, vault and certificate configuration are network-specific.

## Fresh database upgrade

The generic rollout below creates new identities/IPs. It is not an approved
maintenance path for the identity-pinned pre-genesis mainnet hosts above. Those
hosts require a separate identity-preserving migration/recovery procedure.

The management panel operation **Replace nodes with fresh databases** accepts a
release tag. It dispatches `fresh-tag` through the existing approval workflow.
The workflow builds a candidate for the selected network, then:

1. Records the original node count and replacement plan in durable runner state.
2. Creates one new VM with fresh observer keys and two blank data disks. Snapshot
   IDs are explicitly cleared even if the node template contains restore values.
3. Waits for repeated strict native consensus checks on mainnet (Adiri retains
   its existing reference check).
4. Configures and verifies its public TLS proxy when the pool uses public HTTPS.
5. Transfers certificate renewal responsibilities if the retiring VM is the issuer.
   Renewal state and narrowly scoped DNS/vault roles move to the replacement.
   A Certbot staging renewal and vault publication must succeed before retirement.
6. Rechecks sync, drains the old observer, stops it cleanly and deletes its VM,
   attached disks and dedicated networking.
7. Repeats for the other original nodes and promotes the new release only after
   the original count has been restored with replacements.

A one-node pool finishes with one new node. A two-node pool finishes with two new
nodes. Peak capacity is the original count plus one VM and its disks. Every new
node syncs from the network, so allow a long enough `upgrade_timeout_seconds`.
No database snapshots are used for this operation.

Direct CLI use with an already built candidate:

```bash
python3 scripts/pool/fleet.py --config /etc/oprail-observers/mainnet/pool.json \
  --apply replace-fresh "$PINNED_MAINNET_IMAGE"
```

The CLI uses `node_template` from the profile. Each replacement receives a unique
name, DNS label and passphrase. The command shares the fleet operation lock with
other lifecycle operations. The workflow also serializes requests per network.

A sync or TLS failure stops the rollout before retiring that node. Successfully
provisioned replacements remain in inventory for inspection and retry. Request
the same tag again to resume a workflow rollout. Completed steps are skipped and
already provisioned replacements are reused. A partially deleted old VM is
cleaned up using its exact persisted resource manifest. An interruption during
provisioning before the new node is recorded requires inspection of the recorded
replacement name before resuming, avoiding duplicate VMs or accidental overwrite.

## Mainnet management workflow setup

Provision a mainnet operations runner with network access to the mainnet VNet,
using `infra/management/runner.bicep` with `network=mainnet`. Register it with the
`observer-operations-mainnet` runner label. Install its mainnet
profile and private `template.env`, and grant its identity the relevant mainnet
VM/network/registry permissions. Public TLS replacement additionally requires
role-assignment permissions for the certificate issuer handoff.

Configure required reviewers on GitHub environment `observer-operations-mainnet`
before setting repository variable `OBSERVER_MAINNET_ENABLED=true`. The workflow
selects `/etc/oprail-observers/mainnet/pool.json` and uses a separate network
concurrency group. The management website needs its own mainnet settings and
release environment before it can dispatch mainnet requests. Existing Adiri
website settings continue selecting Adiri.

## Small observer disks and automatic growth

New pool observers start with 50 GiB execution and 50 GiB consensus disks. The
`storage` section in each network profile sets the initial capacities and enables
growth at 75% usage by 50 GiB per event. A systemd timer checks both physical data
filesystems independently every five minutes. Bind mounts on the consensus disk
are counted once. Capacity changes retain the configured IOPS and throughput.

The VM's managed identity receives disk read/write permissions scoped to its two
data disks. A disk must be attached to that VM, use Premium SSD v2, be mounted as
the expected whole-disk ext4 device and have no incomplete background copy before
the service attempts an expansion. Growth uses Azure ARM, rescans the device and
runs `resize2fs` online. The service records completed expansions and retries an
interrupted filesystem expansion on its next run. Azure's 64 TiB disk limit is the
default ceiling. Failures and completed actions appear in the system journal:

```bash
sudo systemctl status telcoin-disk-growth.timer
sudo journalctl -u telcoin-disk-growth.service
```

The timer is enabled at creation on new pool VMs. Existing VMs retain their disks
until explicitly replaced. Snapshot restores must use disks at least as large as
the snapshot, so the fleet automatically raises the initial capacity to match a
larger source snapshot. A move from existing 512 GiB disks to 50 GiB therefore
uses the fresh-disk replacement path and syncs from the network.

The `replace` workflow operation accepts the network's promoted image digest. It
uses the current validated release, provisions a fresh replacement, waits for
sync and public HTTPS setup, transfers certificate renewal if needed, then
retires the old observer. It preserves the original node count and shares the
same serialized operation lock as upgrades. This is the storage migration path
when the node software version remains the same.

Existing runner profiles without a `storage` section inherit the repository's
network-specific storage defaults. An explicit runtime `storage` section takes
precedence. Before the first growth-enabled deployment, an operator applies
`infra/pool/disk-growth-access.bicep` with the runner's principal ID. That creates
the custom disk role and delegates only that role to the runner. The VM template
then assigns it at each new data disk scope. Optional `challengeZones` and
`certificateVault` inputs delegate only the DNS contributor and certificate
publisher roles at the dedicated certificate resources for issuer replacement.
The operations runner cannot redefine the custom disk role.

Certificate handoff validates the active lineage named by
`public_rpc.certificate_name` (Adiri: `adiri-rpc-dual`) before moving renewal
responsibility. The DNS hook merges its challenge into existing TXT values using
conditional writes and removes only its own value afterward. A leftover challenge
therefore cannot block renewal or cause another challenge to be deleted. Allow at
least the current 60-second challenge TTL for cached answers to expire. Failed
validation leaves the original issuer's renewal timer enabled and prevents its
retirement.

### Adiri trials from an upstream branch

Database changes on upstream `main` can be tested with fresh disks without
promoting an untested image or modifying the existing observer in place:

1. Request `build` with `refs/heads/main` in the Adiri management workflow and
   approve its environment gate. The Adiri profile builds Telcoin-Association's
   source with the `adiri` feature and records the resolved source commit and
   immutable image digest in `candidate.json` on the runner.
2. After the build succeeds, request `fresh-ref` with `refs/heads/main` and
   approve the rollout. This consumes the existing matching candidate; it does
   not rebuild a branch that may have advanced since the first approval.
3. The normal fresh-database replacement gates apply: blank disks and new keys,
   sync and HTTPS validation, certificate issuer handoff, then retirement of the
   old VM and disks. Only successful completion promotes that image for later
   nodes. With one starting observer, the final fleet remains one observer.

The management page exposes the same two operations. `fresh-ref` is limited to
Adiri by the trusted runner; mainnet continues to use release tags. Retrying an
interrupted rollout reuses its recorded image and replacement VM, and refuses a
changed candidate. Do not build another candidate while a rollout is incomplete.
Allow a sufficiently long runtime `upgrade_timeout_seconds` for network sync;
the current Adiri runner uses 24 hours. New disks use the normal 50 GiB initial
capacity and grow by 50 GiB at 75% usage.
