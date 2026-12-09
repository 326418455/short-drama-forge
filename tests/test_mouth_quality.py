"""Mouth checks must reject blur without confusing different articulations."""
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from remote_media_worker import (detail_metrics, intro_frame_map, landmark_face_box,
                                 lip_boundary_sharpness, match_face_crop,
                                 mouth_quality_passed, silence_blend_weights, smooth_face_boxes)

try:
    import numpy as np
except ImportError:
    np = None


class IntroRecoveryTest(unittest.TestCase):
    def test_opening_uses_a_measured_frame_and_preserves_remaining_frame_numbers(self):
        mapping = intro_frame_map([False] * 6 + [True] * 42, 24, 0.5, 0.4)
        self.assertEqual(mapping[:6], [6] * 6)
        self.assertEqual(mapping[6:], list(range(6, 48)))
        self.assertEqual(len(mapping), 48)

    def test_missing_middle_end_or_all_frames_cannot_be_repaired(self):
        for usable in ([False] * 48, [True] * 20 + [False] + [True] * 27,
                       [False] * 2 + [True] * 45 + [False]):
            with self.subTest(usable=usable):
                with self.assertRaises(ValueError):
                    intro_frame_map(usable, 24, 2, 0.65)

    def test_long_invalid_opening_cannot_turn_into_a_frozen_majority_of_the_shot(self):
        with self.assertRaises(ValueError):
            intro_frame_map([False] * 32 + [True] * 16, 24, 2, 0.65)
        with self.assertRaises(ValueError):
            intro_frame_map([False] * 13 + [True] * 35, 24, 0.5, 0.65)


@unittest.skipIf(np is None, "NumPy is required for measured image detail")
class MouthDetailTest(unittest.TestCase):
    def image(self):
        image = np.random.default_rng(73).uniform(95, 145, (160, 240))
        image[45:115, 50:190] = 120
        image[65:100, 65:175] = 35
        for left in range(70, 170, 12):
            image[67:75, left:left + 8] = 220
        return image

    def test_lip_edge_width_is_independent_of_contrast(self):
        source = self.image()
        before = detail_metrics(source, [0, 0, 240, 160])
        after = detail_metrics(source * 0.5 + 35, [0, 0, 240, 160])
        self.assertAlmostEqual(after["lip_edge_sharpness"] / before["lip_edge_sharpness"], 1, places=8)
        self.assertAlmostEqual(after["perioral_detail"] / before["perioral_detail"], 0.25, places=8)

    def test_a_sharp_closed_mouth_can_replace_an_open_mouth(self):
        source = self.image()
        closed = source.copy()
        closed[60:105, 60:180] = 120
        closed[81:87, 65:175] = 35
        before = detail_metrics(source, [0, 0, 240, 160])
        after = detail_metrics(closed, [0, 0, 240, 160])
        self.assertGreaterEqual(after["perioral_detail"] / before["perioral_detail"], 0.55)
        self.assertGreaterEqual(after["lip_edge_sharpness"] / before["lip_edge_sharpness"], 0.55)

    def test_global_face_blur_fails_surrounding_texture_and_lip_edges(self):
        source = self.image()
        blurred = source.copy()
        for _ in range(4):
            padded = np.pad(blurred, 1, mode="edge")
            blurred = (padded[:-2, :-2] + 2 * padded[:-2, 1:-1] + padded[:-2, 2:]
                       + 2 * padded[1:-1, :-2] + 4 * padded[1:-1, 1:-1] + 2 * padded[1:-1, 2:]
                       + padded[2:, :-2] + 2 * padded[2:, 1:-1] + padded[2:, 2:]) / 16
        before = detail_metrics(source, [0, 0, 240, 160])
        after = detail_metrics(blurred, [0, 0, 240, 160])
        self.assertLess(after["perioral_detail"] / before["perioral_detail"], 0.55)
        self.assertLess(after["lip_edge_sharpness"] / before["lip_edge_sharpness"], 0.55)


@unittest.skipIf(np is None, "NumPy is required for lip-boundary profiles")
class LipBoundaryProfileTest(unittest.TestCase):
    def mouth(self, aperture=20, edge_width=0.45):
        y, x = np.mgrid[:160, :240]
        # A smooth anatomical outline, with the transition width specified
        # independently of the profile-measurement implementation.
        radius = np.sqrt(((x - 120) / 65) ** 2 + ((y - 80) / aperture) ** 2)
        scale = np.sqrt((((x - 120) / 65 ** 2) ** 2 + ((y - 80) / aperture ** 2) ** 2))
        distance = (radius - 1) / np.maximum(scale, 0.01)
        image = 35 + 100 / (1 + np.exp(np.clip(-distance / edge_width, -40, 40)))
        angle = np.linspace(0, 2 * np.pi, 48, endpoint=False)
        outline = np.stack((120 + 65 * np.cos(angle), 80 + aperture * np.sin(angle)), axis=1)
        return image, outline

    def test_blurred_lip_boundary_fails_even_without_surrounding_texture(self):
        source, outline = self.mouth()
        blurred, _ = self.mouth(edge_width=2.6)
        before = lip_boundary_sharpness(source, outline)
        after = lip_boundary_sharpness(blurred, outline)
        self.assertLess(after["sharpness"] / before["sharpness"], 0.55)
        self.assertGreaterEqual(after["profiles"], 6)

    def test_contrast_changes_do_not_change_the_measured_edge_width(self):
        source, outline = self.mouth()
        before = lip_boundary_sharpness(source, outline)
        after = lip_boundary_sharpness(source * 0.5 + 35, outline)
        self.assertAlmostEqual(after["sharpness"] / before["sharpness"], 1, places=8)

    def test_different_apertures_use_their_own_measured_lip_outline(self):
        source, original_outline = self.mouth(aperture=24)
        driven, driven_outline = self.mouth(aperture=7)
        before = lip_boundary_sharpness(source, original_outline)
        after = lip_boundary_sharpness(driven, driven_outline)
        self.assertGreaterEqual(after["sharpness"] / before["sharpness"], 0.75)

    def test_unmeasurable_outline_cannot_create_a_passing_score(self):
        source, outline = self.mouth()
        with self.assertRaises(ValueError):
            lip_boundary_sharpness(np.full_like(source, 120), outline)
        with self.assertRaises(ValueError):
            lip_boundary_sharpness(source, outline + [400, 400])


class FaceCropAndSilenceBlendTest(unittest.TestCase):
    def _fake_points(self):
        pts = [SimpleNamespace(x=0.5, y=0.5) for _ in range(468)]
        pts[33] = SimpleNamespace(x=0.40, y=0.35)
        pts[263] = SimpleNamespace(x=0.60, y=0.35)
        pts[1] = SimpleNamespace(x=0.50, y=0.48)
        pts[61] = SimpleNamespace(x=0.44, y=0.60)
        pts[291] = SimpleNamespace(x=0.56, y=0.60)
        return pts

    def test_match_face_crop_falls_back_to_landmarks_when_sfd_misses(self):
        pts = self._fake_points()
        box, source, extra = match_face_crop([], pts, 768, 1344)
        self.assertEqual(source, "mediapipe_landmark_fallback")
        self.assertEqual(extra, [])
        self.assertEqual(box, landmark_face_box(pts, 768, 1344))
        self.assertLess(box[0], box[2])
        self.assertLess(box[1], box[3])

    def test_match_face_crop_picks_best_duplicate_and_flags_statues(self):
        pts = self._fake_points()
        sfd = [
            [250, 400, 520, 880, 0.88],
            [245, 395, 525, 890, 0.97],
            [10, 10, 80, 100, 0.72],
        ]
        box, source, extra = match_face_crop(sfd, pts, 768, 1344, frame_index=5)
        self.assertEqual(source, "sfd_best_duplicate")
        self.assertEqual(box, (245, 395, 525, 902))
        self.assertEqual(len(extra), 2)

    def test_smooth_face_boxes_reduces_jitter_within_bounds(self):
        raw = [(100, 100, 300, 300), (130, 100, 330, 300), (100, 100, 300, 300)]
        smoothed = smooth_face_boxes(raw, window=3, width=768, height=1344)
        self.assertEqual(smoothed[1], (110, 100, 310, 300))

    def test_silence_blend_weights_crossfade_smoothly_around_speech(self):
        flags = [True, True, True, True, False, False, True, True, True]
        weights = silence_blend_weights(flags, crossfade_frames=2)
        self.assertEqual(weights[0], 0.0)
        self.assertEqual(weights[1], 0.0)
        self.assertGreater(weights[3], weights[2])
        self.assertGreater(weights[2], 0.0)
        self.assertEqual(weights[4], 1.0)
        self.assertEqual(weights[5], 1.0)
        self.assertGreater(weights[6], weights[7])
        self.assertEqual(weights[8], 0.0)

    def test_mouth_quality_passed_strict_and_bounded_soft_mode(self):
        ratios = [0.70] * 96 + [0.53]
        self.assertFalse(mouth_quality_passed(ratios, 0.55, max_soft_fail_fraction=0.0))
        self.assertTrue(mouth_quality_passed(ratios, 0.55, max_soft_fail_fraction=0.02, soft_floor=0.50))
        self.assertFalse(mouth_quality_passed([0.70] * 96 + [0.45], 0.55, max_soft_fail_fraction=0.02, soft_floor=0.50))


if __name__ == "__main__":
    unittest.main()
