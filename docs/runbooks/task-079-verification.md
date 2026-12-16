# Task 079 verification

Verified on 16 December 2026 using the approved local VMware hosts and trusted
HTTPS profile. Base: main `c5b79ed`. Branch:
`phase/staging-runner-provisioning`.

| Check | Staging | Production |
| --- | --- | --- |
| Separate platform / runner VMs | `.10` / `.12` | `.11` / `.13` |
| Windows hostname lookup and native trusted HTTPS | Ready | Ready |
| PostgreSQL and Redis readiness | Both ready | Both ready |
| HTTP to fixed HTTPS redirect | 308 | 308 |
| Management access to machine lease endpoint | 403 | 403 |
| Paired runner authenticated idle lease request | 204 | 204 |
| Other environment's credential on paired endpoint | 401 | 401 |
| Runner to opposite platform HTTPS | Blocked | Blocked |
| External platform ports 5432, 6379, 2375, 2376, 8000, 8080 | Closed | Closed |
| Runner access to platform DB/Redis/Docker TCP ports | Blocked | Blocked |
| Six-service platform isolation audit | Passed | Passed |
| Rootless engine, cgroup v2 and guest isolation audit | Passed | Passed |
| Linux runner suite, including TLS audit regressions | 46 passed | 46 passed |
| Interrupted bootstrap and private resume tests | 3 passed | 3 passed |
| Rootless Docker, scoped controller, cleanup timer | Active | Active |
| Docker restart, firewall restore and subsequent live checks | Passed | Passed |

The platform audits inspected API, worker, dispatcher, web, PostgreSQL and Redis
containers. No platform Docker sockets or runner bearer environment variables
were present. The web proxy had only the reviewed read-only TLS/config binds;
its key was restricted. Published container traffic was covered by DOCKER-USER
and UFW was active. The six platform services recovered after Docker restarts,
including the dispatcher. All four engines were restarted for the recovery
check; both trusted HTTPS readiness and runner access checks passed afterwards.

Each runner audit exercised real isolated PostgreSQL guests, effective quotas,
restricted database roles, single-controller admission and guest cleanup. Each
guest image was pushed through its temporary TLS-verified loopback registry and
pulled by immutable digest before enabling its environment's broker digest.
The registries were removed. Retained image digests:

| Environment | Audited guest image digest |
| --- | --- |
| Staging | `sha256:2a67e62400c24dd4833fff61799f4e3c996c522014b2e1b1a58257b9fcec5987` |
| Production | `sha256:eb1584fb821826d386a91fa532bba96e9cddcc2950223baa2c47081aef7e01f1` |

The two operator accounts, organization/project/environment inventories, runner
credential IDs, bearer secrets, database passwords, TLS leaf keys and CA private
keys are separate. Private material remains outside Git. Only public CA
certificates were installed in Windows and on their matching clients. Public CA
SHA256 fingerprints:

| Environment | CA fingerprint |
| --- | --- |
| Staging | `d4558fcee6bf2f74cfc58bfce48c4ebf6970fc2e44eac4af4a5f92ea2bd30462` |
| Production | `91cd2c8dcdecae16b87c0cc1096fbd8a49e85850ff427feaa3f342f8eeebe575` |

Lint passed for changed Python files and deployment Python scripts. The Windows
targeted suite passed 28 tests with six Linux/runtime-specific skips; those
controls were exercised on the actual Linux runners. The Linux suites above had
no skips. Deployment YAML was validated by Compose on both hosts. These are
local provisioning checks; the five required PR checks still run when a PR is
opened. See the [operating runbook](local-vmware-hosts.md) for setup, certificate
renewal and recovery commands.
