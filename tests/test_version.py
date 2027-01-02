"""The version is in pyproject.toml and in both scripts, which are copied to
machines without the rest of the repo. All three must be the same.

Reads the files as text, so it runs without requests installed (release.yml)."""

import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class TestVersion(unittest.TestCase):
    def test_scripts_match_pyproject(self):
        pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        expected = pyproject["project"]["version"]
        for name in ("fs_proxy_client.py", "fs_proxy_server.py"):
            with self.subTest(script=name):
                text = (ROOT / name).read_text(encoding="utf-8")
                found = re.findall(r'^__version__ = "(.*)"$', text, re.MULTILINE)
                self.assertEqual(found, [expected])


if __name__ == "__main__":
    unittest.main()
