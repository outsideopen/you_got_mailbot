import time
from threading import Condition, Thread

import cv2
import numpy as np
from picamera.array import PiRGBArray
from picamera import PiCamera

from camera.selection import image_quality


CAPTURE_RESOLUTION = (1280, 960)


class Camera:
    """Own captured pixels and fail fast if capture stops producing fresh frames."""
    def __init__(self):
        print("initializing Pi Camera...")
        self.net = cv2.dnn.readNetFromCaffe(
            "camera/deploy.prototext.txt",
            "camera/res10_300x300_ssd_iter_140000.caffemodel")
        self.minimumConfidence = 0.5
        self.condition = Condition()
        self.frame = None
        self.frame_number = 0
        self.last_read = 0
        self.capture_error = None
        self.stopping = False
        self.cap = PiCamera()
        try:
            self.cap.resolution = CAPTURE_RESOLUTION
            self.cap.rotation = 90
            self.cap.framerate = 5
            self.cap.led = False
            self.rawCapture = PiRGBArray(self.cap, size=CAPTURE_RESOLUTION)
            self.captureThread = Thread(target=self.__captureFrame)
            self.captureThread.daemon = True
            self.captureThread.start()
        except Exception:
            self.cap.close()
            raise
        print("camera ready: {}x{} at 5 fps".format(*CAPTURE_RESOLUTION))

    def __captureFrame(self):
        try:
            for capture in self.cap.capture_continuous(
                    self.rawCapture, format="bgr", use_video_port=True):
                # Own the pixels: PiRGBArray's capture buffer is reused.
                frame = capture.array.copy()
                self.rawCapture.truncate(0)
                with self.condition:
                    if self.stopping:
                        break
                    self.frame = frame
                    self.frame_number += 1
                    self.condition.notify_all()
        except Exception as error:
            with self.condition:
                self.capture_error = str(error)
                self.condition.notify_all()
        finally:
            with self.condition:
                if not self.stopping and self.capture_error is None:
                    self.capture_error = "camera capture ended unexpectedly"
                self.condition.notify_all()

    def getFrame(self, timeout=10):
        deadline = time.monotonic() + timeout
        with self.condition:
            while self.frame_number == self.last_read:
                if self.capture_error is not None:
                    raise RuntimeError("camera capture failed: " + self.capture_error)
                if self.stopping:
                    raise RuntimeError("camera is stopping")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise RuntimeError("no fresh camera frame for {} seconds".format(timeout))
                self.condition.wait(remaining)
            if self.capture_error is not None:
                raise RuntimeError("camera capture failed: " + self.capture_error)
            self.last_read = self.frame_number
            return self.frame

    def averageGraySpace(self, grayFrame):
        return float(np.mean(grayFrame))

    def convertGray(self, frame):
        return cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

    def frameQuality(self, grayFrame):
        return image_quality(grayFrame)

    def getFaces(self, frame):
        self.net.setInput(cv2.dnn.blobFromImage(
            cv2.resize(frame, (300, 300)), 1.0, (300, 300),
            (104.0, 177.0, 123.0)))
        return self.net.forward()

    def saveFrame(self, frame, name="image.jpg"):
        if not cv2.imwrite(name, frame):
            raise IOError("could not save camera image: " + name)

    def close(self):
        with self.condition:
            self.stopping = True
            self.condition.notify_all()
        self.captureThread.join(timeout=3)
        self.cap.close()
        self.rawCapture.close()
