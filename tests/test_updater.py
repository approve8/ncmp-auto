from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from ncmp_auto.updater import check_github_release, is_newer_version, parse_semver


class TestUpdater(unittest.TestCase):
    def test_semver_parse_and_compare(self) -> None:
        self.assertEqual(parse_semver("v2.1.0"), (2, 1, 0))
        self.assertEqual(parse_semver("2.0"), (2, 0, 0))
        self.assertTrue(is_newer_version("2.0.0", "v2.1.0"))
        self.assertFalse(is_newer_version("2.1.0", "v2.1.0"))
        self.assertFalse(is_newer_version("2.1.0", "v2.0.9"))

    def test_check_github_release_states(self) -> None:
        newer_resp = mock.Mock(
            status_code=200,
            json=lambda: {
                "tag_name": "v2.2.0",
                "html_url": "https://github.com/approve8/ncmp-auto/releases/tag/v2.2.0",
                "body": "new features",
            },
        )
        res = check_github_release("2.1.0", http_get=lambda *_a, **_kw: newer_resp)
        self.assertTrue(res.ok)
        self.assertTrue(res.has_update)
        self.assertEqual(res.latest_version, "2.2.0")

        same_resp = mock.Mock(status_code=200, json=lambda: {"tag_name": "v2.1.0", "html_url": "https://x"})
        res_same = check_github_release("2.1.0", http_get=lambda *_a, **_kw: same_resp)
        self.assertTrue(res_same.ok)
        self.assertFalse(res_same.has_update)

        not_found = mock.Mock(status_code=404)
        res_404 = check_github_release("2.1.0", http_get=lambda *_a, **_kw: not_found)
        self.assertTrue(res_404.ok)
        self.assertFalse(res_404.has_update)

        def _err(*_a, **_kw):
            raise RuntimeError("offline")

        res_err = check_github_release("2.1.0", http_get=_err)
        self.assertFalse(res_err.ok)
        self.assertIn("offline", res_err.message)


if __name__ == "__main__":
    unittest.main()
