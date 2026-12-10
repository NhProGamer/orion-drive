"""Run with: python3 -m unittest clients/nautilus/test_oriondrive.py (needs nautilus-python)."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(__file__))
import oriondrive  # noqa: E402


class ParseDavUri(unittest.TestCase):
    def test_maps_mount_to_server_and_path(self):
        cases = {
            "davs://drive.example.com/dav/Docs/a%20b.pdf": ("https://drive.example.com", "/Docs/a b.pdf"),
            "dav://10.0.0.2:5212/dav/x.txt": ("http://10.0.0.2:5212", "/x.txt"),
            "davs://user@drive.example.com/dav/": ("https://drive.example.com", "/"),
            "davs://host/sub/dav/Mes%20docs/": ("https://host/sub", "/Mes docs"),
            "davs://[::1]:8443/dav/a": ("https://[::1]:8443", "/a"),
        }
        for uri, want in cases.items():
            self.assertEqual(oriondrive.parse_dav_uri(uri), want, uri)

    def test_rejects_other_locations(self):
        for uri in ("file:///home/me/dav/x", "sftp://host/dav/x", "davs://host/remote.php/webdav/x"):
            self.assertIsNone(oriondrive.parse_dav_uri(uri), uri)


if __name__ == "__main__":
    unittest.main()
