"""Staged installer invoked by deploy.sh; compatible with the Pi's Python 3.5."""
import datetime
import os
from pathlib import Path
import pwd
import shutil
import signal
import subprocess
import sys
import tempfile
import time


SERVICE = "mailbot.service"
APP = Path("/home/pi/you_got_mailbot")
UNIT = Path("/etc/systemd/system/mailbot.service")
HEALTH_CHECK_SECONDS = 15


def report(message, error=False):
    try:
        print(message, file=sys.stderr if error else sys.stdout, flush=True)
    except OSError:
        # Losing the SSH output channel must not prevent rollback.
        pass


def run(arguments, capture=False):
    if capture:
        return subprocess.check_output(arguments, universal_newlines=True).strip()
    subprocess.check_call(arguments)


def systemctl(*arguments):
    return run(["sudo", "-n", "systemctl"] + list(arguments))


def is_active():
    try:
        run(["systemctl", "is-active", "--quiet", SERVICE])
        return True
    except subprocess.CalledProcessError:
        return False


def sync(source, destination, excludes):
    # No --delete: preserve operator files and never roll back runtime queues,
    # credentials, logs, or .git, even if the new bot briefly ran before failing.
    run(["rsync", "-rlt", "--checksum", "--exclude-from=" + str(excludes),
         str(source) + "/", str(destination) + "/"])
    # Python 3.5 trusts timestamp/size-only .pyc headers. A same-size edit in
    # the same second must not accidentally run the previous compiled module.
    for package in ("", "camera", "datalog", "publisher", "slack", "deploy", "tests"):
        directory = Path(destination) / package
        cache = directory / "__pycache__"
        if directory.is_symlink() or cache.is_symlink():
            continue
        for compiled in cache.glob("*.pyc"):
            if (directory / (compiled.name.split(".")[0] + ".py")).is_file():
                compiled.unlink()


def install(source, app=APP, unit=UNIT):
    source, app, unit = Path(source), Path(app), Path(unit)
    excludes = source / "deploy" / "rsync-excludes.txt"
    new_unit = source / "deploy" / "mailbot.service"
    if not app.is_dir() or app.is_symlink() or not unit.is_file():
        raise RuntimeError("expected the existing Pi checkout and installed mailbot.service")
    if source.resolve() == app.resolve() or not excludes.is_file() or not new_unit.is_file():
        raise RuntimeError("run this installer from the temporary deploy.sh upload")
    was_active = is_active()
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = Path(tempfile.mkdtemp(prefix="mailbot-backup-" + stamp + ".", dir=str(app.parent)))
    report("Private backup: " + str(backup))
    # Complete backups before stopping the currently running bot.
    shutil.copytree(str(app), str(backup / "you_got_mailbot"), symlinks=True)
    shutil.copy2(str(unit), str(backup / "mailbot.service"))
    stopped = False
    try:
        stopped = True
        systemctl("stop", SERVICE)
        sync(source, app, excludes)
        run(["sudo", "-n", "install", "-m", "644", str(new_unit), str(unit)])
        systemctl("daemon-reload")
        systemctl("start", SERVICE)  # Type=notify waits for the first fresh camera frame.
        pid = run(["systemctl", "show", "-p", "MainPID", SERVICE], capture=True)
        if not pid.startswith("MainPID=") or pid in ("MainPID=0", "MainPID="):
            raise RuntimeError("service has no main process")
        for second in range(HEALTH_CHECK_SECONDS):
            time.sleep(1)
            if not is_active() or run(["systemctl", "show", "-p", "MainPID", SERVICE],
                                      capture=True) != pid:
                raise RuntimeError("service stopped or restarted during the startup check")
    except BaseException:
        if stopped:
            report("Deployment failed; restoring previous code and service unit...", error=True)
            try:
                systemctl("stop", SERVICE)
                sync(backup / "you_got_mailbot", app, excludes)
                run(["sudo", "-n", "install", "-m", "644",
                     str(backup / "mailbot.service"), str(unit)])
                systemctl("daemon-reload")
                if was_active:
                    systemctl("start", SERVICE)
                report("Previous code restored; backup retained at " + str(backup), error=True)
            except Exception as error:
                report("Automatic rollback also failed: {}. Backup: {}".format(error, backup), error=True)
        raise
    run(["systemctl", "status", SERVICE, "--no-pager"])
    run(["journalctl", "-u", SERVICE, "-n", "20", "--no-pager"])
    report("Service remained active with the same PID for {} seconds. Backup retained: {}"
           .format(HEALTH_CHECK_SECONDS, backup))


def interrupted(signum, frame):
    raise RuntimeError("deployment interrupted by signal " + str(signum))


def main():
    if os.geteuid() == 0 or pwd.getpwuid(os.geteuid()).pw_name != "pi":
        report("Run deploy/deploy.sh on the Mac; its SSH connection must run as pi.", error=True)
        return 1
    for name in ("SIGHUP", "SIGTERM", "SIGINT"):
        signal.signal(getattr(signal, name), interrupted)
    try:
        install(Path(__file__).resolve().parent.parent)
    except Exception as error:
        report("Deployment failed: " + str(error), error=True)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
