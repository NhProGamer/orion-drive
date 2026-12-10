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


class ShareOptions(unittest.TestCase):
    def form(self, **kw):
        f = oriondrive.share_form(None)
        f.update(kw)
        return f

    def test_new_share_sends_only_enabled_options(self):
        self.assertEqual(oriondrive.share_body(self.form()), {"permission": "read"})
        body = oriondrive.share_body(self.form(permission="write", password_on=True, password="pw",
                                               expires_on=True, expires_days=3, limit_on=True, limit=5))
        self.assertEqual(body, {"permission": "write", "password": "pw", "expires_days": 3, "max_downloads": 5})

    def test_edit_sends_only_changes(self):
        share = {"permission": "read", "has_password": True, "expires": "2999-01-01T00:00:00Z",
                 "remain_downloads": 7, "downloads": 3}
        start = oriondrive.share_form(share)
        self.assertTrue(start["password_on"])
        self.assertEqual(start["limit"], 10)  # 3 used + 7 left
        self.assertEqual(oriondrive.share_body(start, share), {})  # keeps password and expiry
        changed = dict(start, password_on=False, expires_on=False, limit=20, permission="write")
        self.assertEqual(oriondrive.share_body(changed, share),
                         {"permission": "write", "password": "", "expires_days": 0, "max_downloads": 20})

    def test_pick_share_prefers_live(self):
        shares = [{"file_id": 1, "token": "dead", "expired": True},
                  {"file_id": 2, "token": "other"},
                  {"file_id": 1, "token": "live"}]
        self.assertEqual(oriondrive.pick_share(shares, 1)["token"], "live")
        self.assertIsNone(oriondrive.pick_share(shares, 3))


if __name__ == "__main__":
    unittest.main()
