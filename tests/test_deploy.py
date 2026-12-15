"""Exercise deployment with fake SSH/systemd; never touch a real service."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parent.parent
RSYNC = shutil.which("rsync")


@unittest.skipUnless(RSYNC, "installer filesystem tests require rsync")
class InstallerTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        self.app = self.base / "you_got_mailbot"
        self.source = self.base / "staged"
        self.unit = self.base / "installed.service"
        for folder in (self.app, self.source):
            for child in ("deploy", "slack", "camera/image/pending", "datalog/logs", ".git"):
                (folder / child).mkdir(parents=True)
        (self.app / "main.py").write_text("old code")
        (self.source / "main.py").write_text("new code")
        (self.app / "camera/cam.py").write_text("old camera")
        (self.source / "camera/cam.py").write_text("new camera")
        (self.app / "camera/__pycache__").mkdir()
        (self.app / "camera/__pycache__/cam.cpython-35.pyc").write_bytes(b"stale bytecode")
        # Same length and mtime: a safe updater must compare contents, not skip it.
        for filename in (self.app / "main.py", self.source / "main.py"):
            os.utime(str(filename), (1234567890, 1234567890))
        (self.app / "operator-notes.txt").write_text("keep me")
        (self.app / "slack/token").write_text("device secret")
        (self.source / "slack/token").write_text("must not deploy")
        (self.app / ".git/config").write_text("device git")
        (self.source / ".git/config").write_text("must not deploy")
        (self.app / "camera/image/pending/old.mail.jpg").write_bytes(b"pending")
        (self.app / "datalog/logs/mailbot.log").write_text("old log")
        self.unit.write_text("old unit")
        (self.source / "deploy/mailbot.service").write_text("new unit")
        shutil.copy2(str(ROOT / "deploy/rsync-excludes.txt"),
                     str(self.source / "deploy/rsync-excludes.txt"))
        spec = importlib.util.spec_from_file_location("installer_under_test", str(ROOT / "deploy/install.py"))
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.calls = []
        self.fail_start = False
        self.fail_copy = False
        self.change_pid = False
        self.active_initially = True
        self.active_checks = 0
        self.pid_checks = 0
        self.addCleanup(patch.stopall)
        patch.object(self.module, "run", side_effect=self.fake_run).start()
        patch.object(self.module.time, "sleep").start()
        patch("builtins.print").start()

    def fake_run(self, arguments, capture=False):
        self.calls.append(arguments)
        if arguments[0] == "rsync":
            if self.fail_copy:
                self.fail_copy = False
                raise subprocess.CalledProcessError(1, arguments)
            # Real rsync, but only between this test's temporary directories.
            subprocess.check_call([RSYNC] + arguments[1:], stdout=subprocess.DEVNULL)
        elif arguments[:3] == ["sudo", "-n", "install"]:
            shutil.copy2(arguments[-2], arguments[-1])
        elif arguments[:3] == ["systemctl", "is-active", "--quiet"]:
            self.active_checks += 1
            if not self.active_initially and self.active_checks == 1:
                raise subprocess.CalledProcessError(3, arguments)
        elif arguments[:3] == ["systemctl", "show", "-p"]:
            self.pid_checks += 1
            return "MainPID=456" if self.change_pid and self.pid_checks > 1 else "MainPID=123"
        elif arguments[:4] == ["sudo", "-n", "systemctl", "start"] and self.fail_start:
            self.fail_start = False
            # Simulate runtime changes before discovering that the new app failed.
            (self.app / "slack/token").write_text("rotated by operator")
            (self.app / "camera/image/pending/old.mail.jpg").unlink()
            (self.app / "camera/image/pending/new.mail.jpg").write_bytes(b"new pending")
            (self.app / "datalog/logs/mailbot.log").write_text("new failure log")
            raise subprocess.CalledProcessError(1, arguments)

    def install(self):
        self.module.install(self.source, self.app, self.unit)

    def starts(self):
        return [item for item in self.calls if item[:4] == ["sudo", "-n", "systemctl", "start"]]

    def test_success_backs_up_privately_and_preserves_runtime_and_operator_files(self):
        self.install()
        self.assertEqual((self.app / "main.py").read_text(), "new code")
        self.assertFalse((self.app / "camera/__pycache__/cam.cpython-35.pyc").exists())
        self.assertEqual(self.unit.read_text(), "new unit")
        self.assertEqual((self.app / "slack/token").read_text(), "device secret")
        self.assertEqual((self.app / ".git/config").read_text(), "device git")
        self.assertEqual((self.app / "operator-notes.txt").read_text(), "keep me")
        self.assertTrue((self.app / "camera/image/pending/old.mail.jpg").exists())
        backups = list(self.base.glob("mailbot-backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].stat().st_mode & 0o777, 0o700)
        self.assertEqual((backups[0] / "you_got_mailbot/main.py").read_text(), "old code")
        self.assertEqual(self.pid_checks, self.module.HEALTH_CHECK_SECONDS + 1)

    def test_startup_failure_rolls_back_code_without_resurrecting_sent_photos(self):
        self.fail_start = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.install()
        self.assertEqual((self.app / "main.py").read_text(), "old code")
        self.assertEqual(self.unit.read_text(), "old unit")
        self.assertEqual((self.app / "slack/token").read_text(), "rotated by operator")
        self.assertFalse((self.app / "camera/image/pending/old.mail.jpg").exists())
        self.assertTrue((self.app / "camera/image/pending/new.mail.jpg").exists())
        self.assertEqual((self.app / "datalog/logs/mailbot.log").read_text(), "new failure log")
        self.assertEqual(len(self.starts()), 2)

    def test_copy_failure_also_restarts_previous_version(self):
        self.fail_copy = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.install()
        self.assertEqual((self.app / "main.py").read_text(), "old code")
        self.assertEqual(len(self.starts()), 1)

    def test_restarting_process_during_health_check_triggers_rollback(self):
        self.change_pid = True
        with self.assertRaisesRegex(RuntimeError, "restarted"):
            self.install()
        self.assertEqual((self.app / "main.py").read_text(), "old code")
        self.assertEqual(self.unit.read_text(), "old unit")

    def test_backup_failure_does_not_stop_service(self):
        with patch.object(self.module.shutil, "copytree", side_effect=IOError("disk full")):
            with self.assertRaises(IOError):
                self.install()
        self.assertFalse(any(item[:3] == ["sudo", "-n", "systemctl"] for item in self.calls))

    def test_failed_update_of_inactive_service_does_not_start_old_service(self):
        self.active_initially = False
        self.fail_start = True
        with self.assertRaises(subprocess.CalledProcessError):
            self.install()
        self.assertEqual(len(self.starts()), 1)


@unittest.skipUnless(shutil.which("bash"), "Mac launcher tests require bash")
class LauncherTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name)
        binaries = self.base / "bin"
        binaries.mkdir()
        self.log = self.base / "commands.jsonl"
        fake = "#!" + sys.executable + "\n" + '''import json, os, sys
name = os.path.basename(sys.argv[0])
args = sys.argv[1:]
with open(os.environ["DEPLOY_TEST_LOG"], "a") as log:
    log.write(json.dumps([name] + args) + "\\n")
failure = os.environ.get("DEPLOY_TEST_FAIL")
if name == "python3" and "unittest" in args and failure == "local-tests":
    sys.exit(1)
if name == "ssh":
    command = args[-1]
    if "mktemp -d" in command:
        print("/home/pi/mailbot-deploy.TEST123")
    if "unittest" in command and failure == "remote-tests":
        sys.exit(1)
    if "install.py" in command and failure == "install":
        sys.exit(1)
'''
        for name in ("ssh", "rsync", "python3"):
            path = binaries / name
            path.write_text(fake)
            path.chmod(0o755)
        self.environment = dict(os.environ, PATH=str(binaries) + os.pathsep + os.environ["PATH"],
                                PYTHON="python3", TMPDIR=str(self.base), DEPLOY_TEST_LOG=str(self.log))

    def launch(self, arguments=(), failure=""):
        self.environment["DEPLOY_TEST_FAIL"] = failure
        return subprocess.run(["bash", str(ROOT / "deploy/deploy.sh")] + list(arguments),
                              env=self.environment, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              universal_newlines=True)

    def commands(self):
        return [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []

    def test_dry_run_does_not_create_remote_stage_or_install(self):
        result = self.launch(["--dry-run"])
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.commands()
        self.assertTrue(any(item[0] == "rsync" and "--dry-run" in item for item in commands))
        self.assertFalse(any("mktemp -d" in item[-1] or "install.py" in item[-1] for item in commands))

    def test_normal_update_tests_remote_stage_before_installing(self):
        result = self.launch(["pi@example.test"])
        self.assertEqual(result.returncode, 0, result.stderr)
        commands = self.commands()
        tested = next(index for index, item in enumerate(commands)
                      if item[0] == "ssh" and "unittest" in item[-1])
        installed = next(index for index, item in enumerate(commands)
                         if item[0] == "ssh" and "install.py" in item[-1])
        self.assertLess(tested, installed)
        self.assertTrue(all("pi@example.test" in item for item in commands if item[0] == "ssh"))

    def test_remote_test_failure_never_installs(self):
        result = self.launch(failure="remote-tests")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any("install.py" in item[-1] for item in self.commands()))

    def test_local_test_failure_never_connects_to_pi(self):
        result = self.launch(failure="local-tests")
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(any(item[0] == "ssh" for item in self.commands()))

    def test_failed_install_retains_remote_stage_for_rollback_or_diagnosis(self):
        result = self.launch(failure="install")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Staging retained", result.stderr)
        self.assertFalse(any("shutil.rmtree" in item[-1] for item in self.commands() if item[0] == "ssh"))

    def test_invalid_host_is_rejected_without_running_commands(self):
        result = self.launch(["pi@mailbox; echo unsafe"])
        self.assertEqual(result.returncode, 2)
        self.assertEqual(self.commands(), [])


if __name__ == "__main__":
    unittest.main()
