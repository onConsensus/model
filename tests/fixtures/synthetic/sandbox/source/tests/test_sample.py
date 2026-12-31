"""Invented workload for the scientific worker."""

import unittest


class TestMeasurement(unittest.TestCase):
    def test_allowed_value(self):
        self.assertEqual(4 + 5, 9)
