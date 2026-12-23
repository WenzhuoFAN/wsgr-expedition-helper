import random
import unittest

from wsgr_bot.human import bezier_points, point_in_box, return_delay


class HumanTests(unittest.TestCase):
    def test_points_stay_inside_and_vary(self):
        rng = random.Random(1)
        pts = {point_in_box(100, 200, 80, 30, rng) for _ in range(200)}
        self.assertGreater(len(pts), 190)  # 几乎不重复
        for x, y in pts:
            self.assertLessEqual(abs(x - 100), 0.35 * 80 + 1e-9)
            self.assertLessEqual(abs(y - 200), 0.35 * 30 + 1e-9)

    def test_bezier_ends_exactly(self):
        pts = bezier_points((0, 0), (300, 100), random.Random(2))
        self.assertEqual(pts[-1], (300, 100))
        self.assertGreaterEqual(len(pts), 6)

    def test_return_delay_range(self):
        rng = random.Random(3)
        vals = [return_delay(120, 720, rng) for _ in range(500)]
        self.assertTrue(all(120 <= v <= 720 for v in vals))
        self.assertGreater(max(vals) - min(vals), 300)
        self.assertEqual(return_delay(60, 60, rng), 60)


if __name__ == "__main__":
    unittest.main()
