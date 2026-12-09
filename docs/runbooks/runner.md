# Rehearsal runner cleanup and recovery

The dedicated runner host uses one controller process for its rootless Docker daemon. Every guest receives a unique name and labels for its sandbox run, lease, and deadline. PostgreSQL data lives in the guest's bounded tmpfs. SQL enters over stdin. The controller creates no per-lease fixture or migration files on the host.

The controller bounds guest commands with a monotonic deadline, removes the guest in a finally block, and runs the same sweep at startup. On restart it waits for any still-active rehearsal guest to finish or expire before polling the broker. Normal shutdown through SIGTERM also runs cleanup. A hard kill leaves recovery to the independent timer. The timer checks every 30 seconds and removes expired guests by Docker container ID. It checks the controller's ownership labels and leaves active guests alone. Older guests with ownership labels and no deadline use a 65-second lifetime from Docker's creation time.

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
