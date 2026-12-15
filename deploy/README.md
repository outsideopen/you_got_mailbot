# Deploying the mailbox repair

The existing installation is `/home/pi/you_got_mailbot`, running as `pi`.
No OS or package upgrade is needed for this change. The service file targets
the Pi's existing systemd 232 and Python 3.5.

## Updating an installation already using this service

Run this on the **Mac** from the repository root:

```sh
./deploy/deploy.sh --dry-run
./deploy/deploy.sh
# Optional SSH alias or user@hostname instead of mailbox:
./deploy/deploy.sh pi@192.168.1.50
```

The script locates its checkout even when called from another directory. It
deploys the **local working tree, including uncommitted files**, not whatever is
currently on GitHub. Mac requirements are Bash, SSH, rsync, and Python 3. SSH must
connect as `pi` with key authentication and passwordless sudo (`sudo -n`). The Pi
must already have rsync, Python 3, and the installed systemd service. Configure
SSH ports/jump hosts in `~/.ssh/config` as usual.

The updater:

1. Snapshots only the code/docs/model/test/deploy directories, excluding secrets,
   `.git`, macOS metadata, runtime images, and logs; tests that snapshot locally.
2. Checks the remote account/tools and rejects the old bot/reboot cron entries.
3. Uploads to a private temporary directory and runs the tests on the Pi while
   the existing service continues running. These tests never own the camera,
   post to Slack, or invoke real systemd changes.
4. Copies the live checkout and service unit into a private, mode-700
   `/home/pi/mailbot-backup-<timestamp>.<random>/` directory. A backup failure
   aborts without stopping the bot. Backups include device credentials; keep them
   private. Old backups are not automatically deleted.
5. Stops the service, syncs code by checksum without `--delete`, clears generated
   bytecode caches for the deployed Python sources (avoiding Python 3.5's
   timestamp-only cache checks), installs the
   current service unit, reloads systemd, starts the bot, and checks for a stable
   running PID for 15 seconds after startup. It then prints status and recent logs.
6. If copying/startup checks fail, attempts to restore the previous code/unit
   and restart it if it was previously running. Rollback preserves the **current**
   credentials, logs, and photo queue, so already-sent photos are not resurrected.

`--dry-run` performs local tests, read-only remote checks, and a checksum-based
preview; it creates no remote staging/backup directory and does not stop the bot.
Neither mode reboots, upgrades packages, changes cron, git-pulls, or deletes
operator files. Interrupted/failed installs retain staging for diagnosis, and
all backups remain on the Pi. A power/network failure can still require manual
recovery; the script cannot guarantee rollback if the Pi becomes unreachable.

This version captures/posts **1280 × 960 JPEGs** and retains at most eight
candidates (about 28 MiB of pixels), rather than twenty high-resolution images
(about 70 MiB). Detection remains 300 × 300 and quality scoring at most 160 pixels
across. Do step 5's physical delivery test after updating: the startup check does
not prove image quality or Slack delivery. No initial screen/cron migration is
needed again if it was already completed.

## 1. Back up the live installation

On the Pi, as `pi`:

```sh
backup="$HOME/mailbot-backup-$(date +%Y%m%d-%H%M%S)"
mkdir -m 700 "$backup"
cp -a /home/pi/you_got_mailbot "$backup/"
cp -p /home/pi/run_mailbot.sh "$backup/"
crontab -l > "$backup/crontab"
printf 'Backup: %s\n' "$backup"
```

Record that backup path. It includes the Pi's uncommitted S3/Slack changes and
credentials; keep it private. Never replace the Pi's checkout with a fresh clone
without first preserving these files.

## 2. Disable the old launcher/reboot schedule and stop the old bot

Run `crontab -e` on the Pi. Remove **only** these existing lines, leaving any
unrelated entries intact:

```cron
@reboot /home/pi/run_mailbot.sh
1 */2 * * * sudo reboot
```

Stop the existing detached screen session:

```sh
screen -S mailbox -X quit
pgrep -af 'python3.*main.py'
```

Verify the old bot process is gone before proceeding; the camera must have
only one owner. If stopping the screen session did not stop it, identify and
terminate that specific old Python PID before starting the service.

## 3. Transfer code without replacing credentials or queued images

From the Mac, in the repository root:

```sh
rsync -av \
  --exclude='.git/' --exclude='.DS_Store' --exclude='__pycache__/' \
  --exclude='*.pyc' --exclude='slack/token*' --exclude='gdrive/*.json' \
  --exclude='camera/image/' --exclude='datalog/logs/' \
  ./ mailbox:/home/pi/you_got_mailbot/
```

Do not add `--delete`. This preserves the device's AWS configuration, Slack
token, old logs, and any pending notifications. Newly needed runtime directories
are created automatically as `pi`.

## 4. Install and start the service

On the Pi:

```sh
sudo install -m 644 /home/pi/you_got_mailbot/deploy/mailbot.service /etc/systemd/system/mailbot.service
sudo systemctl daemon-reload
sudo systemctl enable --now mailbot.service
systemctl status mailbot.service --no-pager
journalctl -u mailbot.service -n 50 --no-pager
```

The service becomes ready only after receiving its first fresh camera frame.
Failures cause an app restart after 10 seconds; a stuck process is killed after
120 seconds without progress, with up to 15 seconds allowed for shutdown.
Startup also has a 60-second timeout. Python fault handling is enabled so a
watchdog abort can record thread stacks in the journal.

## 5. Verify

- Follow logs with `journalctl -fu mailbot.service`. Expect a `healthy:` line
  every minute. The app also keeps rotated logs in `datalog/logs/mailbot.log`.
- Check CPU usage with `top`: idle operation should be substantially below the
  old near-100% busy loop. Face searches still temporarily use a full CPU core.
- Open the mailbox normally for a few seconds and close it. Verify a real Slack
  notification and image, with or without a detected face. This is the required
  end-to-end hardware test; mocked tests cannot prove the camera/lighting/Slack path.
- Face selection may take tens of seconds after the door closes. Logs now report
  how many candidates were examined and the winning face confidence/quality
  score, or the fallback photo quality. Confirm sharp, larger faces are favored;
  a 45-second soft search budget and three-inference cap prevent unlimited work.
- Wait for the 30-second cooldown before testing another delivery. Brightness
  in health logs should be below 100 when closed and above 100 when open. If
  not, investigate lighting or adjust `DOOR_THRESHOLD` in `main.py`.
- Publishing failures must be visible in logs and retain JPEGs in
  `camera/image/pending/`; fixing connectivity/credentials should let retries
  drain the queue. Those photographs must not be committed to git.
- Once normal operation is confirmed, test `sudo systemctl restart mailbot` to
  verify the camera is released and reopened without a whole-Pi reboot.

The software watchdog can recover app stalls, but cannot guarantee recovery from
a camera/firmware fault that actually requires power removal. If this recurs,
capture the journal, `dmesg`, and `vcgencmd get_throttled` before power-cycling.

## Rollback

### Script-generated backups (keep using systemd)

The updater attempts this automatically on installation/startup failure. To do
it manually, use the backup path printed by the script. On the Pi:

```sh
sudo systemctl stop mailbot.service
backup=/home/pi/mailbot-backup-YYYYMMDD-HHMMSS.RANDOM
rsync -rlt --checksum --exclude='.git/' --exclude='slack/token*' \
  --exclude='gdrive/*.json' --exclude='camera/image/' --exclude='datalog/logs/' \
  "$backup/you_got_mailbot/" /home/pi/you_got_mailbot/
sudo install -m 644 "$backup/mailbot.service" /etc/systemd/system/mailbot.service
sudo systemctl daemon-reload
sudo systemctl start mailbot.service
systemctl status mailbot.service --no-pager
```

Do not add `--delete` or restore old copies of the photo queue. Code files
introduced by a newer release may remain unused after a non-deleting rollback.

### Original manual migration backups (return to screen/cron)

On the Pi, substitute the backup path recorded in step 1:

```sh
sudo systemctl disable --now mailbot.service
backup=/home/pi/mailbot-backup-YYYYMMDD-HHMMSS
cp -a "$backup/you_got_mailbot/." /home/pi/you_got_mailbot/
cp -p "$backup/run_mailbot.sh" /home/pi/run_mailbot.sh
crontab "$backup/crontab"
/home/pi/run_mailbot.sh
```

Restoring that crontab restores the former two-hour reboot workaround as well.
If unrelated cron jobs have changed since the backup, merge the old bot lines
with `crontab -e` rather than replacing the entire crontab.
