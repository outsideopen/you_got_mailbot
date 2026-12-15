"""Hardware-free regression tests; safe to run without credentials or network."""
import importlib.util
import os
import sys
import tempfile
import threading
import unittest
from unittest.mock import MagicMock, Mock, call, mock_open, patch

import main


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_module(name, path, dependencies):
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, dependencies):
        spec.loader.exec_module(module)
    return module


class DoorTests(unittest.TestCase):
    def setUp(self):
        self.detector = main.DoorDetector()

    def sample(self, brightness, now, frame=None):
        return self.detector.update(frame, brightness, now)

    def test_closed_mailbox_does_not_buffer_or_trigger(self):
        for now in range(100):
            self.assertIsNone(self.sample(10, now))
        self.assertEqual(len(self.detector.frames), 0)

    def test_single_bright_frame_is_not_a_delivery(self):
        self.sample(150, 0, "flash")
        self.sample(10, 1)
        self.assertIsNone(self.sample(10, 2))
        self.assertEqual(len(self.detector.frames), 0)

    def test_confirmed_close_triggers_only_once(self):
        self.sample(150, 0, "first")
        self.sample(150, 1, "second")
        self.assertIsNone(self.sample(10, 2))
        self.assertEqual(self.sample(10, 3), ["first", "second"])
        self.assertIsNone(self.sample(10, 4))
        self.assertEqual(len(self.detector.frames), 0)

    def test_long_open_door_has_bounded_memory(self):
        for now in range(1000):
            self.sample(150, now, now)
        self.assertEqual(len(self.detector.frames), main.MAX_OPEN_FRAMES)
        self.sample(10, 1000)
        self.assertEqual(self.sample(10, 1001), list(range(980, 1000)))

    def test_cooldown_then_next_delivery(self):
        for now, brightness in enumerate([150, 150, 10, 10]):
            self.sample(brightness, now, now)
        self.sample(150, 4, "ignored")
        self.assertEqual(len(self.detector.frames), 0)
        self.sample(150, 33, "next1")
        self.sample(150, 34, "next2")
        self.sample(10, 35)
        self.assertEqual(self.sample(10, 36), ["next1", "next2"])


class OutboxTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.camera = Mock()

        def save(frame, path):
            with open(path, "wb") as image:
                image.write(b"fake jpeg")

        self.camera.saveFrame.side_effect = save
        self.storage = Mock()
        self.storage.upload.return_value = "https://example.test/image.jpg"
        self.slack = Mock()
        self.log = Mock()
        self.outbox = self.make_outbox()

    def make_outbox(self):
        return main.Outbox(self.camera, self.storage, self.slack, self.log,
                           self.directory.name)

    def test_queue_is_durable_before_publishing(self):
        self.outbox.queue("pixels", False)
        self.assertEqual(len(self.outbox.pending()), 1)
        self.storage.upload.assert_not_called()
        self.slack.post.assert_not_called()
        self.outbox = self.make_outbox()
        self.outbox.publish_one(0)
        self.assertEqual(self.outbox.pending(), [])
        self.assertEqual(self.slack.post.call_args[1]["message"], "Mail-Person Spotted!")

    def test_slack_failure_retains_image_and_backs_off(self):
        self.outbox.queue("pixels", True)
        self.slack.post.side_effect = RuntimeError("Slack rejected post: invalid_auth")
        with patch.object(main.time, "monotonic", return_value=100):
            self.outbox.publish_one(100)
        self.assertEqual(len(self.outbox.pending()), 1)
        self.outbox.publish_one(159)
        self.assertEqual(self.storage.upload.call_count, 1)
        self.slack.post.side_effect = None
        self.outbox.publish_one(160)
        self.assertEqual(self.outbox.pending(), [])
        self.assertEqual(self.storage.upload.call_count, 2)
        self.assertEqual(self.slack.post.call_args[1]["message"],
                         "Mail-Person Spotted! Face Found!")

    def test_s3_failure_does_not_post_or_delete(self):
        self.outbox.queue("pixels", False)
        self.storage.upload.side_effect = IOError("network unavailable")
        self.outbox.publish_one(0)
        self.assertEqual(len(self.outbox.pending()), 1)
        self.slack.post.assert_not_called()

    def test_incomplete_jpeg_is_not_publishable(self):
        with open(os.path.join(self.directory.name, "partial.mail.jpg.tmp.jpg"), "wb"):
            pass
        self.assertEqual(self.outbox.pending(), [])

    def test_failed_save_leaves_no_notification(self):
        def broken_save(frame, path):
            with open(path, "wb") as image:
                image.write(b"partial")
            raise IOError("disk error")

        self.camera.saveFrame.side_effect = broken_save
        with self.assertRaises(IOError):
            self.outbox.queue("pixels", False)
        self.assertEqual(os.listdir(self.directory.name), [])

    def test_full_outbox_does_not_discard_older_images(self):
        for number in range(100):
            with open(os.path.join(self.directory.name, "{}.mail.jpg".format(number)), "wb"):
                pass
        with self.assertRaisesRegex(RuntimeError, "outbox is full"):
            self.outbox.queue("pixels", False)
        self.assertEqual(len(self.outbox.pending()), 100)


class CameraTests(unittest.TestCase):
    def setUp(self):
        self.cv2 = MagicMock()
        self.module = load_module("camera_under_test", "camera/cam.py", {
            "cv2": self.cv2, "numpy": MagicMock(),
            "picamera": MagicMock(), "picamera.array": MagicMock()})
        self.camera = self.module.Camera.__new__(self.module.Camera)
        self.camera.condition = threading.Condition()
        self.camera.frame = None
        self.camera.frame_number = 0
        self.camera.last_read = 0
        self.camera.capture_error = None
        self.camera.stopping = False

    def test_startup_waits_for_first_frame_instead_of_returning_none(self):
        with self.assertRaisesRegex(RuntimeError, "no fresh camera frame"):
            self.camera.getFrame(timeout=0)

    def test_cannot_process_same_frame_repeatedly(self):
        frame = object()
        self.camera.frame = frame
        self.camera.frame_number = 1
        self.assertIs(self.camera.getFrame(), frame)
        with self.assertRaisesRegex(RuntimeError, "no fresh camera frame"):
            self.camera.getFrame(timeout=0)

    def test_capture_exception_reaches_main_thread(self):
        self.camera.cap = Mock()
        self.camera.cap.capture_continuous.side_effect = IOError("camera disconnected")
        self.camera.rawCapture = Mock()
        self.camera._Camera__captureFrame()
        with self.assertRaisesRegex(RuntimeError, "camera disconnected"):
            self.camera.getFrame(timeout=0)

    def test_capture_copies_reusable_pixels(self):
        capture = Mock()
        self.camera.cap = Mock()
        self.camera.cap.capture_continuous.return_value = [capture]
        self.camera.rawCapture = Mock()
        self.camera._Camera__captureFrame()
        self.assertIs(self.camera.frame, capture.array.copy.return_value)
        capture.array.copy.assert_called_once_with()
        self.camera.rawCapture.truncate.assert_called_once_with(0)

    def test_unexpected_end_of_capture_is_an_error(self):
        self.camera.cap = Mock()
        self.camera.cap.capture_continuous.return_value = []
        self.camera.rawCapture = Mock()
        self.camera._Camera__captureFrame()
        with self.assertRaisesRegex(RuntimeError, "ended unexpectedly"):
            self.camera.getFrame(timeout=0)

    def test_failed_image_write_is_not_silent(self):
        self.cv2.imwrite.return_value = False
        with self.assertRaises(IOError):
            self.camera.saveFrame("pixels", "image.jpg")

    def test_close_is_bounded_and_releases_camera(self):
        self.camera.captureThread = Mock()
        self.camera.cap = Mock()
        self.camera.rawCapture = Mock()
        self.camera.close()
        self.camera.captureThread.join.assert_called_once_with(timeout=3)
        self.camera.cap.close.assert_called_once_with()
        self.camera.rawCapture.close.assert_called_once_with()


class FaceSearchTests(unittest.TestCase):
    def test_slow_inference_exhausts_budget_before_next_frame(self):
        camera = Mock()
        camera.getFaces.return_value.shape = (1, 1, 0, 7)
        with patch.dict(sys.modules, {"cv2": Mock(), "numpy": Mock()}), \
                patch.object(main.time, "monotonic", side_effect=[0, 0, 21]), \
                patch.object(main, "notify") as notify:
            selected, face = main.select_frame(camera, list(range(20)), Mock())
        self.assertEqual((selected, face), (10, False))
        camera.getFaces.assert_called_once_with(10)
        notify.assert_called_once_with("WATCHDOG=1")

    def test_no_face_search_is_bounded_and_keeps_middle_frame(self):
        camera = Mock()
        camera.getFaces.return_value.shape = (1, 1, 0, 7)
        frames = list(range(20))
        with patch.dict(sys.modules, {"cv2": Mock(), "numpy": Mock()}):
            selected, face = main.select_frame(camera, frames, Mock())
        self.assertEqual((selected, face), (10, False))
        self.assertEqual(camera.getFaces.call_args_list, [call(10), call(19), call(0)])

    def test_short_events_do_not_search_duplicate_frames(self):
        camera = Mock()
        camera.getFaces.return_value.shape = (1, 1, 0, 7)
        with patch.dict(sys.modules, {"cv2": Mock(), "numpy": Mock()}):
            main.select_frame(camera, ["first", "second"], Mock())
        self.assertEqual(camera.getFaces.call_args_list, [call("second"), call("first")])

    def test_face_uses_copy_and_stops_search_early(self):
        camera = Mock(minimumConfidence=0.96)
        detections = MagicMock()
        detections.shape = (1, 1, 1, 7)
        box = MagicMock()
        box.__mul__.return_value.astype.return_value = [10, 20, 200, 220]
        detections.__getitem__.side_effect = lambda key: 0.99 if key[3] == 2 else box
        camera.getFaces.return_value = detections
        frames = [Mock(), Mock(), Mock()]
        frames[1].copy.return_value.shape = (480, 640, 3)
        cv2 = Mock()
        with patch.dict(sys.modules, {"cv2": cv2, "numpy": Mock()}):
            selected, face = main.select_frame(camera, frames, Mock())
        self.assertTrue(face)
        self.assertIs(selected, frames[1].copy.return_value)
        camera.getFaces.assert_called_once_with(frames[1])
        self.assertIs(cv2.rectangle.call_args[0][0], selected)


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.module = load_module("slack_under_test", "slack/slackPublisher.py",
                                  {"slackclient": Mock()})
        self.publisher = self.module.Spublisher.__new__(self.module.Spublisher)
        self.publisher.client = Mock()

    def test_slack_rejection_raises(self):
        self.publisher.client.api_call.return_value = {"ok": False, "error": "invalid_auth"}
        with self.assertRaisesRegex(RuntimeError, "invalid_auth"):
            self.publisher.post("https://example.test/image.jpg")

    def test_slack_has_timeout_and_checks_success(self):
        self.publisher.client.api_call.return_value = {"ok": True}
        self.assertEqual(self.publisher.post("url"), {"ok": True})
        self.assertEqual(self.publisher.client.api_call.call_args[1]["timeout"], 15)

    def test_slack_token_is_stripped(self):
        with patch("builtins.open", mock_open(read_data="dummy-token\n")), \
                patch("builtins.print"):
            self.module.Spublisher()
        self.module.SlackClient.assert_called_once_with("dummy-token")

    def test_s3_has_bounded_retries_and_correct_url_escaping(self):
        config = Mock()
        module = load_module("s3_under_test", "publisher/s3.py", {
            "boto3": Mock(), "botocore": Mock(), "botocore.config": config})
        publisher = module.S3()
        config.Config.assert_called_once_with(connect_timeout=5, read_timeout=15,
                                              retries={"max_attempts": 2})
        url = publisher.upload("image.jpg", "2026-12-14 12:16:00.123")
        self.assertTrue(url.endswith("2026-12-14%2012%3A16%3A00.123.jpg"))


class LogTests(unittest.TestCase):
    def test_logs_are_flushed_before_shutdown_and_rotation_is_bounded(self):
        module = load_module("log_under_test", "datalog/log.py", {})
        with tempfile.TemporaryDirectory() as directory:
            original_handler = module.RotatingFileHandler

            def handler(filename, **options):
                return original_handler(os.path.join(directory, "mailbot.log"), **options)

            with patch.object(module, "RotatingFileHandler", side_effect=handler), \
                    patch.object(module.os, "makedirs"), patch.object(module.sys, "stdout"):
                log = module.Log()
                try:
                    log.printWrite("visible before shutdown")
                    with open(os.path.join(directory, "mailbot.log")) as logfile:
                        self.assertIn("visible before shutdown", logfile.read())
                    self.assertEqual(log.logger.handlers[0].maxBytes, 1024 * 1024)
                    self.assertEqual(log.logger.handlers[0].backupCount, 3)
                finally:
                    log.close()


class WatchdogTests(unittest.TestCase):
    def test_manual_run_does_not_require_systemd(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(main.socket, "socket") as sock:
            main.notify("WATCHDOG=1")
        sock.assert_not_called()

    def test_notify_supports_abstract_socket(self):
        with patch.dict(os.environ, {"NOTIFY_SOCKET": "@mailbot"}), \
                patch.object(main.socket, "socket") as sock:
            main.notify("WATCHDOG=1")
        connection = sock.return_value.__enter__.return_value
        connection.connect.assert_called_once_with("\0mailbot")
        connection.sendall.assert_called_once_with(b"WATCHDOG=1")

    def test_frame_failure_exits_nonzero_and_cleans_up(self):
        camera_module, log_module, storage_module, slack_module = [Mock() for _ in range(4)]
        camera = camera_module.Camera.return_value
        camera.getFrame.side_effect = [object(), RuntimeError("stale camera")]
        camera.averageGraySpace.return_value = 10
        with patch.dict(sys.modules, {
                "camera.cam": camera_module, "datalog.log": log_module,
                "publisher.s3": storage_module, "slack.slackPublisher": slack_module}), \
                patch.object(main, "Outbox"), patch.object(main, "notify") as notify, \
                patch.object(main.signal, "signal"), patch.object(main.time, "sleep"), \
                patch.object(main.faulthandler, "enable"):
            result = main.main()
        self.assertEqual(result, 1)
        camera.close.assert_called_once_with()
        log_module.Log.return_value.close.assert_called_once_with()
        self.assertEqual(notify.call_args_list[:2], [call("READY=1"), call("WATCHDOG=1")])
        self.assertEqual(notify.call_args_list.count(call("WATCHDOG=1")), 1)


if __name__ == "__main__":
    unittest.main()
