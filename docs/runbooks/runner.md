# Rehearsal runner cleanup and recovery

The dedicated runner host uses one controller process for its rootless Docker daemon. Every guest receives a unique name and labels for its sandbox run, lease, and deadline. PostgreSQL data lives in the guest's bounded tmpfs. SQL enters over stdin. The controller creates no per-lease fixture or migration files on the host.

The controller bounds guest commands with a monotonic deadline, removes the guest in a finally block, and runs the same sweep at startup. On restart it waits for any still-active rehearsal guest to finish or expire before polling the broker. Normal shutdown through SIGTERM also runs cleanup. A hard kill leaves recovery to the independent timer. The timer checks every 30 seconds and removes expired guests by Docker container ID. It checks the controller's ownership labels and leaves active guests alone. Older guests with ownership labels and no deadline use a 65-second lifetime from Docker's creation time.

## Audit the deployment before enabling rehearsal

1. Provision a separate Ubuntu VM for the runner and keep the platform services outside it. On Windows 11 Home, VMware Workstation Pro can host the VM locally at no cost. Windows 11 Pro or Enterprise also supports Hyper-V. Disable shared folders and Docker socket forwarding. WSL2 distros share a Linux kernel and can be used for component testing. The separate VM supplies the host-level boundary in the [runner profile](../adr/runner.md). [VMware Workstation](https://blogs.vmware.com/cloud-foundation/2026/05/14/announcing-vmware-workstation-and-fusion-26h1/) · [Hyper-V installation](https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/get-started/install-hyper-v) · [WSL architecture](https://learn.microsoft.com/en-us/windows/wsl/about)
2. Install rootless Docker in the VM under the dedicated unprivileged runner account. Use its local Unix socket and keep the Docker API off TCP. Enable its user systemd manager, and delegate CPU, memory and PID controllers under cgroup v2. Check the VM boundary and that the platform has no route to a Docker API. [Docker rootless setup](https://docs.docker.com/engine/security/rootless/) · [Rootless resource limits](https://docs.docker.com/engine/security/rootless/tips/#limiting-resources)
3. Install the expiry timer below. With the controller stopped, pre-pull the approved guest image by registry digest and run the runner audit from the runner account. On the platform host, run the platform audit for the live Compose project. Set `PLATFORM_COMPOSE_PROJECT` to that project's name.

   ```sh
   # Runner VM
   docker pull "$RUNNER_GUEST_IMAGE"
   PYTHONPATH=backend:. python3 -m tools.runner_controller.audit --image "$RUNNER_GUEST_IMAGE"

   # Platform host
   PYTHONPATH=backend:. python3 -m tools.runner_controller.audit --platform-project "$PLATFORM_COMPOSE_PROJECT"
   ```

4. Save both JSON outputs and record the VM, socket, firewall and cleanup timer verification in the deployment record. Repeat the audit when the deployment boundary or guest digest changes. Leave `RUNNER_IMAGE_DIGEST` unset in the platform API and worker whenever a required control cannot be verified. The controller checks its own runtime and guest before contacting the broker.

The runner audit covers guest network, privilege and mounts, effective resource limits, restricted PostgreSQL role, the single controller slot, and guest removal. The platform audit checks the web proxy, API, worker, dispatcher, platform database and Redis for Docker access and host bind mounts. The platform database uses its local data volume and an image that includes the initialization script. The deployment trusts the dedicated VM operator, controller, pinned guest image, and platform broker. The guest receives no platform credentials.

### Task 060 verification record

On 11 December 2026, 40 runner tests passed on Docker Desktop, including live guest inspection, quotas, PostgreSQL role restrictions and cleanup. The Linux-only controller lock passed separately in an unprivileged test container. The platform audit passed on a disposable Compose stack with a fresh migrated PostgreSQL volume and a cached web image. The local API and worker ran with rehearsal disabled, and the runner engine check rejected Docker Desktop because it was rootful.

The deployment audit then passed on the dedicated Ubuntu 24.04 VMware VM at 11:09 IST and on the separate Windows Compose platform at 11:13 IST on the same day. The VM used an unprivileged runner account, a local rootless Docker Unix socket, systemd cgroup v2, no VMware shared folders, and no Docker TCP listener. The live guest audit verified network and mount isolation, seccomp, effective CPU, memory, swap, PID and tmpfs limits, restricted PostgreSQL permissions, and guest removal. A second controller was denied the slot, and the installed cleanup service removed an expired guest.

The audited guest was built from commit `21aa360` and staged through a VM-loopback TLS registry. Its manifest digest was `sha256:1cf0c77e9a4fa19b7cdee209225e719716e2e6a34dcfec44858e4628397fcd28`. The platform audit passed for the web proxy, API, worker, dispatcher, PostgreSQL and Redis on the fresh `mg-rehearsal-platform` deployment. The web proxy used the cached image built after the last frontend and proxy source change. The platform kept rehearsal disabled during the audit.

## Enable the runner host timer

Install these user units on the dedicated runner host as the same account that runs rootless Docker. The service ships with a checkout path of `~/migrationguard`, the user Docker socket, and `/usr/bin/python3`. Use Python 3.12 and adjust the service file if the checkout or Python lives elsewhere.

```sh
mkdir -p ~/.config/systemd/user
cp infra/deploy/systemd/migrationguard-runner-cleanup.{service,timer} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now migrationguard-runner-cleanup.timer
systemctl --user list-timers migrationguard-runner-cleanup.timer
```

A lingering user manager keeps the timer and rootless daemon available across logouts. Follow the runner host's rootless Docker setup for enabling lingering. [Docker rootless mode](https://docs.docker.com/engine/security/rootless/) · [systemd timers](https://www.freedesktop.org/software/systemd/man/latest/systemd.timer.html)

## Check or recover a runner host

```sh
systemctl --user start migrationguard-runner-cleanup.service
journalctl --user -u migrationguard-runner-cleanup.service -n 30
docker ps -a --filter label=com.migrationguard.kind=rehearsal
```

A timed-out rehearsal reports `wall_timeout` when removal succeeds. Startup or runtime infrastructure failures report `retryable_infrastructure`. If removal cannot be confirmed, the controller attempts to post that retryable result for the current lease and stops taking work. Verify the Docker daemon and timer before restarting the controller. The timer can safely repeat an interrupted sweep.
