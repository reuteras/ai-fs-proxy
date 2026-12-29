"""Tests for fs_proxy_client.py: the /fwd/ paths and the request/response
files on the queue. A thread stands in for the server."""

import json
import logging
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import fs_proxy_client as c

logging.disable(logging.CRITICAL)


class TestForwardUrl(unittest.TestCase):
    def test_cases(self):
        cases = {
            "/fwd/https/llm.example.com/v1/chat": "https://llm.example.com/v1/chat",
            "/fwd/http/10.0.0.5:8000/api/x": "http://10.0.0.5:8000/api/x",
            "/fwd/ftp/host/x": None,
            "/fwd/https/": None,
            "/fwd/https": None,
            "/v1/chat": None,
            "/fwdx/https/h/x": None,
        }
        for path, url in cases.items():
            with self.subTest(path=path):
                self.assertEqual(c.forward_url(path), url)


class TestSendRequest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.proxy = c.FileSystemProxy(tmp.name)

    def serve_once(self, status_code=200):
        """Answer the first request file like the server does; return what it read."""
        seen = {}

        def run():
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                for req in self.proxy.requests_dir.glob("*.json"):
                    seen.update(json.loads(req.read_text()))
                    resp = {"id": seen["id"], "status_code": status_code, "headers": {}, "body": "ok"}
                    tmp = self.proxy.responses_dir / f"{seen['id']}.tmp"
                    tmp.write_text(json.dumps(resp))
                    tmp.rename(self.proxy.responses_dir / f"{seen['id']}.json")
                    return
                time.sleep(0.01)

        thread = threading.Thread(target=run)
        thread.start()
        self.addCleanup(thread.join)
        return seen

    def test_round_trip_and_cleanup(self):
        seen = self.serve_once(201)
        with mock.patch.object(c, "POLL_INTERVAL", 0.01):
            resp = self.proxy.send_request("POST", "/v1/chat", {"X": "1"}, b"hello")
        self.assertEqual(resp["status_code"], 201)
        self.assertEqual((seen["method"], seen["path"], seen["body"]), ("POST", "/v1/chat", "hello"))
        self.assertNotIn("url", seen)
        # The client's ids are UUIDs.
        self.assertRegex(seen["id"], r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
        self.assertEqual(list(self.proxy.requests_dir.iterdir()), [])
        self.assertEqual(list(self.proxy.responses_dir.iterdir()), [])

    def test_fwd_path_sends_the_full_url(self):
        seen = self.serve_once()
        with mock.patch.object(c, "POLL_INTERVAL", 0.01):
            self.proxy.send_request("GET", "/fwd/https/llm.example.com/v1/models", {}, None)
        self.assertEqual(seen["url"], "https://llm.example.com/v1/models")
        self.assertIsNone(seen["body"])

    def test_timeout_gives_a_504_and_removes_the_request(self):
        with mock.patch.object(c, "REQUEST_TIMEOUT", 0.05), mock.patch.object(c, "POLL_INTERVAL", 0.01):
            resp = self.proxy.send_request("GET", "/v1/models", {}, None)
        self.assertEqual(resp["status_code"], 504)
        self.assertEqual(list(self.proxy.requests_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
