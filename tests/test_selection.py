"""Selection policies need neither real images nor third-party packages."""
import unittest

from camera.selection import FrameBuffer, FrameCandidate, best_photo, face_score, shortlist


class BufferTests(unittest.TestCase):
    def test_buffer_is_bounded_through_arbitrarily_long_opening(self):
        buffer = FrameBuffer(capacity=20)
        buffer.add("early sharp frame", 0, 1.0)
        for index in range(1, 10000):
            buffer.add(index, index * 0.5, 0.2)
            self.assertLessEqual(len(buffer), 20)
        candidates = list(buffer)
        self.assertEqual(candidates[0].frame, "early sharp frame")
        self.assertGreater(candidates[-1].timestamp, 4500)
        self.assertEqual(candidates, sorted(candidates, key=lambda item: item.timestamp))

    def test_best_frame_in_time_bin_wins(self):
        buffer = FrameBuffer(interval=1)
        buffer.add("blurry", 0, 0.2)
        buffer.add("sharp", 0.2, 0.9)
        buffer.add("later but worse", 0.4, 0.3)
        self.assertEqual([item.frame for item in buffer], ["sharp"])

    def test_merging_bins_preserves_quality_not_just_recency(self):
        buffer = FrameBuffer(capacity=2, interval=1)
        buffer.add("good first", 0, 0.9)
        buffer.add("worse second", 1, 0.2)
        buffer.add("recent", 2, 0.4)
        self.assertEqual([item.frame for item in buffer], ["good first", "recent"])

    def test_clear_resets_time_origin_and_sampling_resolution(self):
        buffer = FrameBuffer(capacity=2)
        buffer.add("first", 0, 0.5)
        buffer.add("much later", 1000, 0.5)
        buffer.clear()
        buffer.add("new event", 2000, 0.5)
        self.assertEqual(buffer.origin, 2000)
        self.assertEqual(buffer.bin_width, 0.5)
        self.assertEqual([item.frame for item in buffer], ["new event"])

    def test_invalid_buffer_sizes_are_rejected(self):
        for capacity, interval in ((0, 0.5), (20, 0), (-1, 1)):
            with self.assertRaises(ValueError):
                FrameBuffer(capacity, interval)


class ShortlistTests(unittest.TestCase):
    def candidate(self, timestamp, quality):
        return FrameCandidate("frame{}".format(timestamp), timestamp, quality)

    def test_shortlist_spreads_across_event_instead_of_cluster_of_sharp_neighbors(self):
        candidates = [self.candidate(0, 0.99), self.candidate(0.5, 0.98),
                      self.candidate(1, 0.97), self.candidate(4, 0.4),
                      self.candidate(5, 0.6), self.candidate(8, 0.3),
                      self.candidate(10, 0.5)]
        self.assertEqual([item.timestamp for item in shortlist(candidates, 3)], [0, 5, 10])

    def test_shortlist_searches_highest_quality_candidate_first(self):
        candidates = [self.candidate(0, 0.4), self.candidate(5, 0.9),
                      self.candidate(10, 0.7)]
        self.assertEqual([item.timestamp for item in shortlist(candidates, 3)], [5, 10, 0])

    def test_same_time_and_short_events_do_not_duplicate_candidates(self):
        candidates = [self.candidate(0, 0.4), self.candidate(0, 0.9)]
        self.assertEqual(shortlist(candidates, 3), [candidates[1]])
        self.assertEqual(shortlist(candidates[:1], 3), candidates[:1])

    def test_empty_and_zero_limit_shortlists(self):
        self.assertEqual(shortlist([], 3), [])
        self.assertEqual(shortlist([self.candidate(0, 0.5)], 0), [])

    def test_fallback_quality_is_more_important_than_position(self):
        candidates = [self.candidate(0, 0.9), self.candidate(5, 0.2),
                      self.candidate(10, 0.4)]
        self.assertEqual(best_photo(candidates), candidates[0])

    def test_quality_ties_prefer_middle_photo(self):
        candidates = [self.candidate(index, 0.5) for index in range(5)]
        self.assertEqual(best_photo(candidates), candidates[2])


class FaceScoreTests(unittest.TestCase):
    def test_sharp_well_exposed_face_beats_slightly_higher_confidence(self):
        self.assertGreater(face_score(0.97, 0.1, 0.9), face_score(0.999, 0.1, 0.2))

    def test_larger_face_is_preferred_with_other_factors_equal(self):
        self.assertGreater(face_score(0.99, 0.1, 0.8), face_score(0.99, 0.005, 0.8))

    def test_score_is_bounded_for_valid_inputs(self):
        self.assertEqual(face_score(0, 0, 0), 0)
        self.assertAlmostEqual(face_score(1, 1, 1), 1)


if __name__ == "__main__":
    unittest.main()
