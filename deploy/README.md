# Deploying the mailbox repair

The existing installation is `/home/pi/you_got_mailbot`, running as `pi`.
No OS or package upgrade is needed for this change. The service file targets
the Pi's existing systemd 232 and Python 3.5.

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
