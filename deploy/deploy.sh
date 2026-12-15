#!/bin/bash
# macOS Bash 3.2 compatible. Deploy this working tree, not a remote git branch.
set -euo pipefail

usage() {
    echo "Usage: $0 [--dry-run] [SSH_HOST]"
    echo "Default SSH host: mailbox (must connect as pi with passwordless sudo)."
    echo "Pushes this checkout, including uncommitted changes; does not git pull or reboot."
}

host=mailbox
host_set=0
dry_run=0
for argument in "$@"; do
    case "$argument" in
        --help|-h) usage; exit 0 ;;
        --dry-run) dry_run=1 ;;
        -*) usage >&2; exit 2 ;;
        *)
            if [[ "$host_set" == 1 ]]; then usage >&2; exit 2; fi
            host=$argument
            host_set=1
            ;;
    esac
done
if [[ ! "$host" =~ ^[a-zA-Z0-9_.@-]+$ ]]; then
    echo "Use an SSH host alias, hostname, or pi@hostname; configure ports in ~/.ssh/config." >&2
    exit 2
fi

root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
python=${PYTHON:-python3}
for command in "$python" ssh rsync mktemp; do
    command -v "$command" >/dev/null || { echo "Required command not found: $command" >&2; exit 1; }
done
ssh_options=(-o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=3)
rsync_ssh='ssh -o BatchMode=yes -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=3'
temporary=$(mktemp -d "${TMPDIR:-/tmp}/mailbot-deploy.XXXXXX")
remote_stage=
installing=0

cleanup() {
    status=$?
    trap - EXIT
    if [[ -n "$remote_stage" && ( "$installing" == 0 || "$status" == 0 ) ]]; then
        # remote_stage is validated below; delete only our own temporary upload.
        if ! ssh "${ssh_options[@]}" "$host" \
                "python3 -c 'import shutil; shutil.rmtree(\"$remote_stage\")'"; then
            echo "Warning: temporary upload remains at $host:$remote_stage" >&2
        fi
    elif [[ -n "$remote_stage" ]]; then
        # A disconnected SSH session might still be rolling back remotely.
        echo "Staging retained after failed/interrupted installation: $host:$remote_stage" >&2
    fi
    "$python" -c 'import shutil, sys; shutil.rmtree(sys.argv[1])' "$temporary"
    exit "$status"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

mkdir "$temporary/source"
payload=(main.py README.md LICENSE camera datalog publisher slack tests deploy)
sources=()
for path in "${payload[@]}"; do sources+=("$root/$path"); done
rsync -rlt --exclude-from="$root/deploy/rsync-excludes.txt" \
    "${sources[@]}" "$temporary/source/"
echo "Testing a snapshot of the local working tree..."
(cd "$temporary/source" && "$python" -m unittest discover -s tests)

echo "Checking $host (no service changes yet)..."
ssh "${ssh_options[@]}" "$host" bash -s <<'REMOTE'
set -eu
test "$(id -un)" = pi || { echo "SSH must connect as pi." >&2; exit 1; }
for tool in python3 rsync systemctl sudo; do command -v "$tool" >/dev/null; done
sudo -n true
test -d /home/pi/you_got_mailbot
test -f /etc/systemd/system/mailbot.service || {
    echo "Install the systemd service using deploy/README.md before using this updater." >&2
    exit 1
}
if crontab -l 2>/dev/null | grep -E '^[[:space:]]*(@reboot[[:space:]]+/home/pi/run_mailbot[.]sh|1[[:space:]]+\*/2[[:space:]]+\*[[:space:]]+\*[[:space:]]+\*[[:space:]]+sudo[[:space:]]+reboot)' >/dev/null; then
    echo "Remove the legacy bot launcher/two-hour reboot cron entries first; see deploy/README.md." >&2
    exit 1
fi
REMOTE

if [[ "$dry_run" == 1 ]]; then
    rsync -rlt --checksum --dry-run --itemize-changes -e "$rsync_ssh" \
        --exclude-from="$root/deploy/rsync-excludes.txt" \
        "$temporary/source/" "$host:/home/pi/you_got_mailbot/"
    echo "Dry run complete: no files changed on the Pi; service was not stopped."
    exit 0
fi

stage=$(ssh "${ssh_options[@]}" "$host" 'mktemp -d /home/pi/mailbot-deploy.XXXXXX')
if [[ ! "$stage" =~ ^/home/pi/mailbot-deploy\.[a-zA-Z0-9]+$ ]]; then
    echo "Unexpected temporary directory from SSH; refusing to continue: $stage" >&2
    exit 1
fi
remote_stage=$stage
echo "Uploading to temporary staging (the existing bot is still running)..."
rsync -rlt --itemize-changes -e "$rsync_ssh" \
    "$temporary/source/" "$host:$remote_stage/"
echo "Running hardware-free tests on the Pi before touching the service..."
ssh "${ssh_options[@]}" "$host" \
    "cd $remote_stage && python3 -m unittest discover -s tests"
echo "Installing with a private backup and automatic rollback on failure..."
installing=1
ssh "${ssh_options[@]}" "$host" "python3 $remote_stage/deploy/install.py"
echo "Deployment complete. Open/close the mailbox to verify the Slack image."
