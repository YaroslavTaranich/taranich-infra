import unittest

from rehearse_capacity import summary


class Capacity(unittest.TestCase):
    def test_measure_peaks_across_different_intervals(self):
        rows = [(4, 100, 20, 8192, 4096, 1024, 8192),
                (4, 140, 30, 8192, 6144, 3072, 6144),
                (4, 160, 45, 8192, 3072, 2048, 7168)]
        result = summary(rows)
        self.assertEqual(result["cpu_peak"], 3)
        self.assertEqual(result["ram_peak"], 6)
        self.assertEqual(result["disk_growth_kib"], 2048)
        self.assertEqual(result["free_min"], 6)

    def test_unusable_samples_fail(self):
        start = (4, 100, 20, 8192, 4096, 1024, 8192)
        for rows in ([start], [start, start], [start, (4, 110, 90, *start[3:])],
                     [start, (8, 110, 25, *start[3:])]):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                summary(rows)
