# Mainnet bootstrap and fresh database upgrades

## Mainnet inputs

Telcoin documents chain ID 731 (`0x2db`) for mainnet and 2017 (`0x7e1`) for Adiri.
Mainnet builds omit the `adiri` feature and run with `--chain mainnet`. Observer
role comes from committee membership. Each new VM generates its own observer
keys. The generic VM path keeps keys on the OS disk. The identity-preserving
pre-genesis mainnet preparation below instead stores keys on the consensus SSD.

Original bootstrap sources checked on November 21, 2026; the ceremony audit below
was refreshed December 1, 2026:

- https://docs.telcoin.network/evm-compatibility.html
- https://docs.telcoin.network/getting-started/installing-a-release.html
- https://docs.telcoin.network/getting-started/hardware-requirements.html
- https://docs.telcoin.network/getting-started/public-rpc-nodes.html

On December 1, the public release list still exposed only `v0.18.0-adiri`, and
`https://rpc.telcoin.network` returned chain ID 2017 in a live check. Obtain
an approved mainnet release tag and an independent HTTPS reference RPC that
returns 731 from Telcoin before applying the bootstrap. The script verifies the
reference and resolves the tag before creating Azure resources.

`infra/pool/mainnet.json` defines a separate observer resource group
`oprail-observer-mainnet`, registry, image repository, VNet (`10.54.0.0/16`), private
load balancer, and API network (`10.53.0.0/16`). Check those address ranges against
any other networks you intend to peer. The reference URL is deliberately empty
until supplied to bootstrap.

## December 2 genesis: the two existing OpRail observers

Readiness audited December 1, 2026. **VMs and preserved identities exist, but host readiness is blocked by
missing vTPM; mainnet runtime and public RPC activation are also incomplete.**

| Resource | Prepared value |
| --- | --- |
| Resource group | `oprail-observer-mainnet`, Central US |
| Node 1 | `mainnet-observer-1`, P2P IP `172.202.91.52` |
| Node 2 | `mainnet-observer-2`, P2P IP `20.9.67.253` |
| Each VM | D4s_v6, 4 vCPU / 16 GiB RAM |
| Each node's data disks | Two 50 GiB Premium SSD v2 disks, 5,000 IOPS / 125 MB/s each |
| Public RPC load-balancer IP | `172.202.58.13` |
| Proposed public RPC name | `rpc.oprail.com`; no A record at the audit |
| Service state | Hosts running; Telcoin service masked/inactive; no runtime containers |
| Identity custody | Persistent consensus SSD, matching public exports, enabled per-node Key Vault passphrase/identity backups |

**The mainnet consensus SSD also contains private identity material.** Treat its
snapshots as sensitive. Do not format or wipe that disk, or use generic snapshot
cloning/fresh-key replacement for these identity-pinned nodes. Any fresh-database
maintenance must preserve the identity directory and locked P2P IPs.

Both nodes currently have no Azure security profile and no guest TPM device.
Resolve this before using the official TPM-dependent runtime: validate Gen2/OS
and extension compatibility, retain recoverable disk/identity backups, then
upgrade the existing VMs to Trusted Launch with vTPM using Azure's documented
deallocate/update/start procedure. This has not been applied by this read-only
audit. Do not regenerate identity keys or replace the VMs to address it. See
https://learn.microsoft.com/azure/virtual-machines/trusted-launch-existing-vm?tabs=cli .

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

### Today: one read-only preflight command

From the repository root, authenticated to the Pay-As-You-Go subscription:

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

1. Resolve the missing vTPM host prerequisite above, then obtain the approved **mainnet** release/image digest, its signed verification
   material, final genesis/committee/parameters bundle and hashes, any separate
   bootstrap/trusted-peer configuration, expected execution genesis hash, and a
   trusted reference RPC returning chain ID **731 / `0x2db`**. The available
   `v0.18.0-adiri` image was used only for offline key generation; it is not the
   mainnet runtime. The operator guide still describes mainnet configuration pins
   and the reference RPC as launch-time inputs: https://run.telcoin.network/guide .
2. Finalize and dry-run an **in-place activation** against those inputs. It must
   retain these VMs/disks/identities, install verified mainnet configuration and
   runtime, retrieve each node's matching passphrase on-host, and install the
   intended systemd/readiness configuration. **That activation command is not yet
   implemented in this repository. Do not substitute `systemctl unmask/start`:
   there is no installed runtime configuration to start.** This is a remaining
   engineering gate, alongside the release/genesis inputs.
3. Activate node 1 privately and verify its identity is unchanged, it unlocks its
   existing keys, serves chain 731, and has the ceremony's genesis hash. Activate
   node 2 in place and perform the same checks. Verify each follows consensus and
   compare heights/common block hashes with the approved independent reference.
4. For public RPC, configure DNS to the **load-balancer IP**, issue/sync the
   matching certificate, install proxy/readiness rules, rate-limit/API-key policy
   and mainnet monitoring. For the proposed name, the A record is `rpc` ->
   `172.202.58.13`. Neither `rpc.oprail.com` nor `rpc-mainnet.oprail.com` resolved at
   the audit. Test each backend separately before accepting public traffic. The
   mainnet management/monitoring runtime and operations runner are also still
   required; Adiri's hardcoded monitoring scope does not cover mainnet.
5. Once both observers are synced and serving correctly, configure the mainnet
   operations runner and its restricted SSH/identity access, then enable mainnet
   operations/backups. Perform the first two-node snapshot proof while the other
   node serves RPC. Follow `infra/management/on-demand-runner.md`, mainnet section.

Public DNS/TLS is not required just to follow genesis privately. Keep public
service acceptance distinct from initial network participation. Do not enable
mainnet automation solely because the hosts pass preflight.

### After activation: one diagnostic command

Use the actual approved values; these flags do not install or change anything:

```bash
python3 scripts/mainnet/readiness.py --runtime \
  --reference-rpc https://APPROVED-MAINNET-REFERENCE \
  --genesis-hash 0xAPPROVED_64_HEX_GENESIS_HASH \
  --output /tmp/oprail-mainnet-runtime-check.json
```

For an official installer using `telcoin.service`, add
`--service-unit telcoin.service`. Otherwise the expected project unit is
`telcoin-observer.service`. The reference must be HTTPS without embedded
credentials/query tokens. Runtime verification checks local chain ID, approved
or reference genesis, reference chain ID, common block hash and a gap within three
blocks on each host. A missing/unreachable reference never claims sync. Peer count
and `eth_syncing` are diagnostic fields, not sufficient proof of consensus sync.
`runtime_verified=true` is node/reference verification, not public launch approval.

| Symptom | First path |
| --- | --- |
| `masked` / no runtime configuration before activation | Expected prepared state. Complete the verified in-place activation; do not regenerate identities. |
| Identity/IP fingerprint mismatch | Stop activation. Compare the ceremony public exports and locked IPs. Recover the original identity from its protected backup instead of generating a replacement. |
| `TPM device is unavailable` | Check Azure Trusted Launch/vTPM configuration and guest `/dev/tpmrm0`. Preserve existing identity files; complete the reviewed security upgrade before activation. |
| Key/passphrase unlock failure | Stop retries that might replace files. Check the node's own vault access and matching backup/secret versions on-host; do not print passphrases or private seeds. |
| RPC unavailable after activation | Check the selected service unit, required mounts, disk free space, image-pull/auth status and its journal. Keep public readiness disabled until repaired. |
| Chain ID `2017` instead of `731` | Wrong runtime/configuration or reference. Stop mainnet exposure and correct the verified inputs. |
| Genesis hash mismatch | Wrong ceremony bundle/network; stop before advertising or serving the node. |
| Height not advancing / lag growing | Check QUIC 49590/49594 UDP in both Azure and host firewall, advertised static IPs, clocks, bootstrap/trusted-peer configuration and consensus/epoch progress in logs. |
| `eth_syncing=false` but reference gap remains | Treat it as behind. Use reference heights and common block hashes, not that flag alone. |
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

Preview after obtaining the two mainnet inputs:

```bash
python3 scripts/pool/bootstrap.py \
  --config infra/pool/mainnet.json \
  --env-file .env.observer-mainnet-1 \
  --release-tag "$MAINNET_RELEASE_TAG" \
  --reference-rpc "$MAINNET_REFERENCE_RPC"
```

Add `--apply` to build the network-specific digest-pinned image, create isolated
networking and provision exactly one observer with blank disks. The script waits
for sync and matching block hashes before promoting the image. Resource groups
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
3. Waits for repeated strict sync checks against the reference RPC.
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
