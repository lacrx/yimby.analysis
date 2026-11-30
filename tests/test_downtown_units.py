#!/usr/bin/env python3
"""downtown_units.place tries the parcel centroid, then the GIS zone, then lat/lon.

Zone must beat coordinates: a vague address geocodes to a street far from the
parcel. A row with none of the three is unplaced, not "rest of city".

    python3 -m unittest discover -s tests -v
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "lib"))
sys.path.insert(0, str(ROOT / "analysis"))

try:
    from shapely.geometry import box
    import downtown_units as du
except ImportError:  # shapely lives in the watchdog venv
    du = None

DOWNTOWN = None if du is None else box(-117.39, 33.19, -117.37, 33.21)
INSIDE = ("33.2", "-117.38")
OUTSIDE = ("33.0", "-117.0")


@unittest.skipIf(du is None, "shapely not installed")
class Place(unittest.TestCase):
    def place(self, apn, latlon=("", ""), centroids=None, zones=None):
        row = {"APN": apn, "LATITUDE": latlon[0], "LONGITUDE": latlon[1]}
        return du.place(row, centroids or {}, zones or {}, DOWNTOWN)

    def test_centroid_first(self):
        self.assertEqual(self.place("1", OUTSIDE, centroids={"1": (-117.38, 33.2)}), (True, "centroid"))

    def test_zone_beats_latlon(self):
        self.assertEqual(self.place("2", OUTSIDE, zones={"2": ["D-1"]}), (True, "zone"))
        self.assertEqual(self.place("3", INSIDE, zones={"3": ["RS"]}), (False, "zone"))

    def test_latlon_last(self):
        self.assertEqual(self.place("4", INSIDE), (True, "latlon"))

    def test_unplaced(self):
        self.assertEqual(self.place("5"), (None, None))


if __name__ == "__main__":
    unittest.main()
