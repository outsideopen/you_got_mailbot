"""Mailbox door detection, bounded face search, and reliable publishing."""
import datetime
import faulthandler
import os
import signal
import socket
import sys
import time
import traceback
from collections import deque


SAMPLE_INTERVAL = 0.5
MAX_OPEN_FRAMES = 20
MAX_FACE_FRAMES = 3
FACE_SEARCH_SECONDS = 20
DOOR_THRESHOLD = 100
COOLDOWN = 30


def notify(message):
    """Notify systemd only from the main processing loop, never a timer thread."""
    address = os.environ.get("NOTIFY_SOCKET")
    if not address:
        return
    if address.startswith("@"):
        address = "\0" + address[1:]
    with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as connection:
        connection.settimeout(1)
        connection.connect(address)
        connection.sendall(message.encode("utf-8"))


class DoorDetector:
    """Confirm transitions with two samples; retain at most ten seconds of video."""
    def __init__(self):
        self.frames = deque(maxlen=MAX_OPEN_FRAMES)
        self.was_bright = False
        self.is_open = False
        self.cooldown_until = 0

    def update(self, frame, brightness, now):
        if now < self.cooldown_until:
            return None
        bright = brightness > DOOR_THRESHOLD
        if bright:
            self.frames.append(frame)
            if self.was_bright:
                self.is_open = True
        elif not self.was_bright:
            frames = list(self.frames) if self.is_open else None
            self.frames.clear()
            self.is_open = False
            if frames:
                self.cooldown_until = now + COOLDOWN
            self.was_bright = False
            return frames
        self.was_bright = bright
        return None


def select_frame(camera, frames, log):
    """Try representative frames, not an unlimited backlog of DNN inferences."""
    import cv2
    import numpy as np

    middle = len(frames) // 2
    indices = []
    for index in (middle, len(frames) - 1, 0):
        if index not in indices:
            indices.append(index)
    started = time.monotonic()
    for index in indices[:MAX_FACE_FRAMES]:
        # One inference can itself take many seconds on a first-generation Zero.
        # Check between calls; systemd handles a call that never returns.
        if time.monotonic() - started >= FACE_SEARCH_SECONDS:
            log.printWrite("face search time budget reached")
            break
        frame = frames[index]
        faces = camera.getFaces(frame)
        notify("WATCHDOG=1")
        for i in range(faces.shape[2]):
            confidence = faces[0, 0, i, 2]
            if confidence <= camera.minimumConfidence:
                continue
            frame = frame.copy()
            height, width = frame.shape[:2]
            box = faces[0, 0, i, 3:7] * np.array([width, height, width, height])
            start_x, start_y, end_x, end_y = box.astype("int")
            cv2.rectangle(frame, (start_x, start_y), (end_x, end_y), (0, 0, 255), 2)
            cv2.putText(frame, "{:.2f}%".format(confidence * 100),
                        (start_x, max(15, start_y - 10)),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.45, (0, 0, 255), 2)
            log.printWrite("face found: {:.3f}".format(confidence))
            return frame, True
    log.printWrite("no face found; using middle frame")
    return frames[middle], False


class Outbox:
    """Keep failed notifications across restarts, with bounded disk use and retries."""
    def __init__(self, camera, storage, slack, log, path="camera/image/pending"):
        self.camera = camera
        self.storage = storage
        self.slack = slack
        self.log = log
        self.path = path
        self.retry_at = 0
        os.makedirs(path, exist_ok=True)

    def pending(self):
        return sorted(name for name in os.listdir(self.path)
                      if name.endswith((".face.jpg", ".mail.jpg")))

    def queue(self, frame, face):
        if len(self.pending()) >= 100:
            raise RuntimeError("notification outbox is full (100 images)")
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")
        name = stamp + (".face.jpg" if face else ".mail.jpg")
        path = os.path.join(self.path, name)
        # Publish only complete JPEGs after a crash during image encoding.
        temporary = path + ".tmp.jpg"
        try:
            self.camera.saveFrame(frame, temporary)
            os.replace(temporary, path)
        finally:
            if os.path.exists(temporary):
                os.remove(temporary)
        self.log.printWrite("queued image: " + name)

    def publish_one(self, now):
        if now < self.retry_at:
            return
        pending = self.pending()
        if not pending:
            return
        name = pending[0]
        path = os.path.join(self.path, name)
        stamp, kind, extension = name.rsplit(".", 2)
        try:
            url = self.storage.upload(path, stamp)
            notify("WATCHDOG=1")
            message = "Mail-Person Spotted!"
            if kind == "face":
                message += " Face Found!"
            self.slack.post(url, message=message, name=stamp)
        except Exception as error:
            self.log.printWrite("publish failed; retaining image and retrying in 60s: "
                                + str(error))
            self.retry_at = time.monotonic() + 60
            return
        os.remove(path)
        self.retry_at = 0
        self.log.printWrite("uploaded image and confirmed Slack post: " + name)


def main():
    from camera.cam import Camera
    from datalog.log import Log
    from publisher.s3 import S3
    from slack.slackPublisher import Spublisher

    faulthandler.enable()
    log = Log()
    camera = None
    stopping = [False]

    def stop(signum, frame):
        stopping[0] = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        camera = Camera()
        camera.minimumConfidence = 0.96
        outbox = Outbox(camera, S3(), Spublisher(), log)
        detector = DoorDetector()
        heartbeat_at = 0
        ready = False
        while not stopping[0]:
            started = time.monotonic()
            frame = camera.getFrame(timeout=10)
            brightness = camera.averageGraySpace(camera.convertGray(frame))
            if not ready:
                log.printWrite("starting main loop; first fresh camera frame received")
                notify("READY=1")
                ready = True
            notify("WATCHDOG=1")
            frames = detector.update(frame, brightness, started)
            if frames:
                log.printWrite("door closed; searching {} buffered frames (at most {})"
                               .format(len(frames), MAX_FACE_FRAMES))
                selected, face = select_frame(camera, frames, log)
                outbox.queue(selected, face)
            outbox.publish_one(time.monotonic())
            if started >= heartbeat_at:
                status = "brightness={:.1f}, door={}, buffered={}, pending={}".format(
                    brightness, "open" if detector.is_open else "closed",
                    len(detector.frames), len(outbox.pending()))
                log.printWrite("healthy: " + status)
                notify("STATUS=" + status)
                heartbeat_at = started + 60
            time.sleep(max(0, SAMPLE_INTERVAL - (time.monotonic() - started)))
    except Exception:
        log.printWrite("fatal error:\n" + traceback.format_exc())
        return 1
    finally:
        log.printWrite("stopping MailBot")
        if camera is not None:
            camera.close()
        log.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
