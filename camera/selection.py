"""Cheap photo-quality scoring and bounded, time-diverse frame retention."""
import math
from collections import namedtuple


FrameCandidate = namedtuple("FrameCandidate", "frame timestamp quality")


class FrameBuffer:
    """Keep the best photo in adaptive time bins spanning the whole opening.

    When the opening outgrows the window, merge neighboring bins rather than
    throwing away its beginning. Only full-resolution candidate frames are held;
    quality measurements are small scalars computed once at capture time.
    """
    def __init__(self, capacity=20, interval=0.5):
        if capacity < 1 or interval <= 0:
            raise ValueError("frame capacity and interval must be positive")
        self.capacity = capacity
        self.interval = interval
        self.clear()

    def clear(self):
        self.bins = {}
        self.origin = None
        self.bin_width = self.interval

    def __len__(self):
        return len(self.bins)

    def __iter__(self):
        return iter(sorted(self.bins.values(), key=lambda candidate: candidate.timestamp))

    def add(self, frame, timestamp, quality):
        if self.origin is None:
            self.origin = timestamp
        bucket = int(max(0, timestamp - self.origin) / self.bin_width)
        while bucket >= self.capacity:
            merged = {}
            # Explicit ordering also makes quality ties deterministic on Python 3.5.
            for index, candidate in sorted(self.bins.items()):
                index //= 2
                if index not in merged or candidate.quality > merged[index].quality:
                    merged[index] = candidate
            self.bins = merged
            self.bin_width *= 2
            bucket //= 2
        candidate = FrameCandidate(frame, timestamp, quality)
        if bucket not in self.bins or quality > self.bins[bucket].quality:
            self.bins[bucket] = candidate


def best_photo(candidates):
    """Prefer quality; use proximity to the event's middle to break ties."""
    middle = (min(item.timestamp for item in candidates)
              + max(item.timestamp for item in candidates)) / 2
    return max(candidates, key=lambda item: (item.quality, -abs(item.timestamp - middle)))


def shortlist(candidates, limit):
    """Choose the best photo from each temporal segment, then rank by quality."""
    if limit <= 0 or not candidates:
        return []
    start = min(item.timestamp for item in candidates)
    span = max(item.timestamp for item in candidates) - start
    if span <= 0:
        return [best_photo(candidates)]
    groups = {}
    for candidate in candidates:
        index = min(limit - 1, int(limit * (candidate.timestamp - start) / span))
        groups.setdefault(index, []).append(candidate)
    selected = [best_photo(group) for group in groups.values()]
    return sorted(selected, key=lambda item: (-item.quality, item.timestamp))


def image_quality(gray):
    """Score sharpness and unclipped exposure, using at most 160-pixel images.

    This is a photo-quality heuristic, not a face detector. It intentionally
    doesn't require a particular mean brightness (or skin tone).
    """
    import cv2
    import numpy as np

    if gray.size == 0:
        return 0.0
    height, width = gray.shape[:2]
    scale = min(1.0, 160.0 / max(height, width))
    # INTER_AREA's integer-downsampling path raises SIGILL in the office Pi's
    # OpenCV 3.4.4 ARMv6 build. Bilinear resize also matches the existing DNN path.
    sample = cv2.resize(gray, (max(1, int(width * scale)), max(1, int(height * scale))),
                        interpolation=cv2.INTER_LINEAR)
    variance = float(cv2.Laplacian(sample, cv2.CV_32F).var())
    sharpness = variance / (variance + 100.0)
    exposure = 1.0 - float(np.mean((sample <= 12) | (sample >= 243)))
    return 0.7 * sharpness + 0.3 * exposure


def face_score(confidence, area_fraction, quality):
    """Among accepted faces, favor sharpness/exposure and useful face size."""
    size = min(1.0, 2 * math.sqrt(max(0.0, area_fraction)))
    return 0.55 * quality + 0.30 * size + 0.15 * confidence
