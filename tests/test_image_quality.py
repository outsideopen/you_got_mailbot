"""Optional real-image tests: run on the Pi, skip without OpenCV/NumPy."""
import unittest
import os
import tempfile
from unittest.mock import Mock, patch

import main
from camera.selection import FrameCandidate, image_quality

try:
    import cv2
    import numpy as np
except ImportError:
    cv2 = np = None


@unittest.skipIf(cv2 is None, "optional OpenCV/NumPy image tests require vision packages")
class ImageQualityTests(unittest.TestCase):
    def sharp_image(self):
        y, x = np.indices((120, 160))
        return (((x // 8 + y // 8) % 2) * 100 + 70).astype(np.uint8)

    def test_sharp_image_beats_motion_blurred_image(self):
        sharp = self.sharp_image()
        blurred = cv2.GaussianBlur(sharp, (31, 31), 0)
        self.assertGreater(image_quality(sharp), image_quality(blurred))

    def test_black_and_white_frames_have_no_useful_quality(self):
        self.assertEqual(image_quality(np.zeros((120, 160), dtype=np.uint8)), 0)
        self.assertEqual(image_quality(np.full((120, 160), 255, dtype=np.uint8)), 0)

    def test_clipped_exposure_is_penalized(self):
        well_exposed = self.sharp_image()
        overexposed = np.clip(well_exposed.astype(np.int16) + 120, 0, 255).astype(np.uint8)
        self.assertGreater(image_quality(well_exposed), image_quality(overexposed))

    def test_does_not_require_particular_mean_brightness(self):
        dark = np.full((80, 80), 40, dtype=np.uint8)
        light = np.full((80, 80), 180, dtype=np.uint8)
        self.assertAlmostEqual(image_quality(dark), image_quality(light))

    def test_small_and_empty_face_crops_are_safe(self):
        # Include the integer downsampling ratios that crash INTER_AREA on ARMv6.
        for shape in ((1, 1), (24, 24), (240, 320), (480, 640), (960, 1280), (0, 0)):
            score = image_quality(np.full(shape, 120, dtype=np.uint8))
            self.assertGreaterEqual(score, 0)
            self.assertLessEqual(score, 1)

    def test_high_resolution_jpeg_keeps_original_dimensions(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "image.jpg")
            frame = np.full((960, 1280, 3), 120, dtype=np.uint8)
            self.assertTrue(cv2.imwrite(path, frame))
            self.assertEqual(cv2.imread(path).shape, (960, 1280, 3))

    def test_real_face_crops_choose_sharper_photo_without_modifying_original(self):
        blurry = np.full((480, 640, 3), 120, dtype=np.uint8)
        sharp_gray = cv2.resize(self.sharp_image(), (640, 480), interpolation=cv2.INTER_NEAREST)
        sharp = cv2.cvtColor(sharp_gray, cv2.COLOR_GRAY2BGR)
        original = sharp.copy()
        detections = np.zeros((1, 1, 1, 7), dtype=np.float32)
        detections[0, 0, 0, 2:] = [0.99, 0.25, 0.25, 0.75, 0.75]
        camera = Mock(minimumConfidence=0.96)
        camera.getFaces.return_value = detections
        camera.convertGray.side_effect = lambda frame: cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        camera.frameQuality.side_effect = image_quality
        candidates = [FrameCandidate(blurry, 0, 0.9), FrameCandidate(sharp, 1, 0.8)]
        with patch.object(main, "notify"):
            selected, face = main.select_frame(camera, candidates, Mock())
        self.assertTrue(face)
        self.assertTrue(np.array_equal(sharp, original))
        self.assertTrue(np.array_equal(selected[10, 10], original[10, 10]))
        self.assertFalse(np.array_equal(selected, original))
        self.assertEqual(camera.getFaces.call_count, 2)


if __name__ == "__main__":
    unittest.main()
