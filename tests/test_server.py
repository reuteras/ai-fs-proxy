"""Tests for fs_proxy_server.py. Upstream HTTP is a fake session; nothing
reaches the network."""

import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import fs_proxy_server as s

logging.disable(logging.CRITICAL)

RID = "0f8fad5b-d9cb-469f-a165-70867728950e"  # a request id, as the client makes them


class TestUrlAllowed(unittest.TestCase):
    PREFIXES = (
        "https://llm.example.com/v1",
        "https://*.corp.example/",
        "http://10.0.0.5:8000/api/",
    )

    def check(self, urls, expected):
        for url in urls:
            with self.subTest(url=url):
                self.assertIs(s.url_allowed(url, list(self.PREFIXES)), expected)

    def test_allowed(self):
        self.check(
            [
                "https://llm.example.com/v1",
                "https://llm.example.com/v1/chat/completions",
                "https://llm.example.com:443/v1/x",  # the default port
                "https://LLM.EXAMPLE.COM/v1",  # host names are not case sensitive
                "https://llm.example.com./v1",  # trailing dot
                "https://a.corp.example/x",
                "https://a.b.corp.example/",
                "http://10.0.0.5:8000/api/x",
            ],
            True,
        )

    def test_path_must_start_at_a_segment_boundary(self):
        self.check(["https://llm.example.com/v10", "https://llm.example.com/", "https://llm.example.com"], False)

    def test_other_hosts_ports_and_schemes(self):
        self.check(
            [
                "https://llm.example.com.evil/v1",
                "https://evil.llm.example.com/v1",
                "https://llm.example.com:8443/v1",
                "http://llm.example.com/v1",
                "ftp://llm.example.com/v1",
                "http://10.0.0.5/api/x",  # port 80, not 8000
                "https://llm.example.com:99999/v1",  # invalid port
                "//llm.example.com/v1",  # no scheme
                "",
            ],
            False,
        )

    def test_wildcard_needs_a_subdomain(self):
        self.check(["https://corp.example/", "https://evilcorp.example/", "https://corp.example.evil/"], False)

    def test_tricks_are_refused(self):
        self.check(
            [
                "https://user@llm.example.com/v1",
                "https://llm.example.com@evil.example/v1",
                "https://llm.example.com\\@evil.example/v1",
                "https://llm.example.com/v1/../admin",
                "https://llm.example.com/v1/%2e%2e/admin",
                "https://llm.example.com/v1/%2E%2E/admin",
                "https://llm.example.com/v1/./x",
            ],
            False,
        )

    def test_scheme_only_prefix(self):
        self.assertTrue(s.url_allowed("https://anything.test/x", ["https://"]))
        self.assertFalse(s.url_allowed("http://anything.test/x", ["https://"]))

    def test_no_prefixes_allow_nothing(self):
        self.assertFalse(s.url_allowed("https://llm.example.com/v1", []))


class TestJoinUrl(unittest.TestCase):
    def test_cases(self):
        cases = [
            ("http://h/v1", "/v1/chat", "http://h/v1/chat"),
            ("http://h/v1/", "v1/models", "http://h/v1/models"),
            ("http://h/v1", "/chat", "http://h/v1/chat"),
            ("http://h/v1", "/v1", "http://h/v1"),
            ("http://h/v1", "/v1?x=1", "http://h/v1?x=1"),
            ("http://h/v1", "/v10/x", "http://h/v1/v10/x"),
            ("http://h:11434", "/v1/x", "http://h:11434/v1/x"),
            # A host named as the first segment is not a duplicate.
            ("http://api", "/api/generate", "http://api/api/generate"),
            ("http://api/", "/api/generate", "http://api/api/generate"),
            ("http://api/api", "/api/generate", "http://api/api/generate"),
            ("http://h", "/", "http://h/"),
        ]
        for base, path, url in cases:
            with self.subTest(base=base, path=path):
                self.assertEqual(s.join_url(base, path), url)

    def test_key_env_name(self):
        self.assertEqual(s.key_env_name("my-vllm.2"), "FS_PROXY_KEY_MY_VLLM_2")


class FakeResponse:
    def __init__(self, status_code=200, headers=None, text="", lines=()):
        self.status_code = status_code
        self.headers = headers or {"Content-Type": "application/json"}
        self.text = text
        self.lines = list(lines)

    def iter_lines(self, decode_unicode=False):
        return iter(self.lines)


class FakeSession:
    def __init__(self, response=None, error=None):
        self.response = response or FakeResponse(text='{"ok": true}')
        self.error = error
        self.calls = []

    def request(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        return self.response


class ServerTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.queue = Path(tmp.name)

    def server(self, session=None, **kwargs):
        kwargs.setdefault("api_base", "http://default/v1")
        srv = s.FileSystemProxyServer(str(self.queue), **kwargs)
        self.addCleanup(srv.executor.shutdown)
        srv.session = session or FakeSession()
        return srv

    def request(self, srv, **data):
        data.setdefault("id", RID)
        path = srv.requests_dir / f"{data['id']}.json"
        path.write_text(json.dumps(data))
        srv.process_request(path)

    def response(self, request_id=RID):
        return json.loads((self.queue / "responses" / f"{request_id}.json").read_text())


class TestResolve(ServerTestCase):
    def test_upstreams_and_default(self):
        srv = self.server(
            api_key="dk",
            upstreams={
                "ollama": {"api_base": "http://gpu:11434/v1", "api_key": None},
                "vllm": {"api_base": "https://v/v1", "api_key": "vk"},
            },
        )
        self.assertEqual(srv.resolve("/ollama/v1/chat"), ("http://gpu:11434/v1/chat", None))
        self.assertEqual(srv.resolve("/vllm/v1/models"), ("https://v/v1/models", "vk"))
        self.assertEqual(srv.resolve("/v1/chat"), ("http://default/v1/chat", "dk"))
        # Only a whole first segment selects an upstream.
        self.assertEqual(srv.resolve("/ollamax/v1"), ("http://default/v1/ollamax/v1", "dk"))

    def test_no_default(self):
        srv = self.server(api_base=None, upstreams={"ollama": {"api_base": "http://gpu/v1"}})
        self.assertIsNone(srv.resolve("/other/v1"))


class TestProcessRequest(ServerTestCase):
    def test_normal_request(self):
        session = FakeSession(FakeResponse(201, {"Content-Type": "application/json"}, '{"a": 1}'))
        srv = self.server(session)
        self.request(srv, method="post", path="/v1/chat", headers={"X": "1"}, body="hi")
        call = session.calls[0]
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], "http://default/v1/chat")
        self.assertEqual(call["data"], b"hi")
        self.assertTrue(call["allow_redirects"])
        resp = self.response()
        self.assertEqual((resp["id"], resp["status_code"], resp["body"]), (RID, 201, '{"a": 1}'))
        self.assertEqual(list((self.queue / "responses").glob("*.tmp")), [])

    def test_server_key_replaces_the_client_key(self):
        session = FakeSession()
        srv = self.server(session, api_key="server-key")
        self.request(srv, path="/v1/chat", headers={"authorization": "Bearer placeholder", "X": "1"})
        self.assertEqual(session.calls[0]["headers"], {"X": "1", "Authorization": "Bearer server-key"})

    def test_client_key_is_kept_without_a_server_key(self):
        session = FakeSession()
        srv = self.server(session)
        self.request(srv, path="/v1/chat", headers={"Authorization": "Bearer client"})
        self.assertEqual(session.calls[0]["headers"], {"Authorization": "Bearer client"})

    def test_client_url_not_allowed_is_refused(self):
        session = FakeSession()
        srv = self.server(session, allow_urls=["https://llm.example.com/v1"])
        self.request(srv, url="https://evil.example/v1/chat")
        self.assertEqual(session.calls, [])
        resp = self.response()
        self.assertEqual(resp["status_code"], 403)
        self.assertIn("not in the server's --allow-url list", resp["body"])

    def test_client_urls_are_off_by_default(self):
        session = FakeSession()
        srv = self.server(session)
        self.request(srv, url="https://llm.example.com/v1/chat")
        self.assertEqual(session.calls, [])
        self.assertIn("disabled (server has no --allow-url)", self.response()["body"])

    def test_allowed_client_url_gets_no_server_key_and_no_redirects(self):
        session = FakeSession()
        srv = self.server(session, api_key="server-key", allow_urls=["https://llm.example.com/v1"])
        self.request(srv, url="https://llm.example.com/v1/chat", headers={"X": "1"})
        call = session.calls[0]
        self.assertEqual(call["url"], "https://llm.example.com/v1/chat")
        self.assertEqual(call["headers"], {"X": "1"})
        self.assertFalse(call["allow_redirects"])

    def test_no_upstream(self):
        srv = self.server(api_base=None, upstreams={"ollama": {"api_base": "http://gpu/v1"}})
        self.request(srv, path="/other/v1")
        resp = self.response()
        self.assertEqual(resp["status_code"], 404)
        self.assertIn("known prefixes: /ollama", resp["body"])

    def test_upstream_error_becomes_a_502(self):
        srv = self.server(FakeSession(error=ConnectionError("refused")))
        self.request(srv, path="/v1/chat")
        resp = self.response()
        self.assertEqual(resp["status_code"], 502)
        self.assertEqual(json.loads(resp["body"])["error"]["message"], "Proxy error: refused")

    def test_unreadable_request_is_skipped(self):
        srv = self.server()
        bad = srv.requests_dir / "bad.json"
        bad.write_text("{not json")
        srv.process_request(bad)
        self.assertEqual(list((self.queue / "responses").iterdir()), [])


class TestStreaming(ServerTestCase):
    def files(self):
        return sorted(p.name for p in (self.queue / "responses").iterdir())

    def test_sse_chunks(self):
        lines = ["data: {\"n\": 1}", "", ": comment", "data: {\"n\": 2}", "data: [DONE]", "data: {\"n\": 3}"]
        session = FakeSession(FakeResponse(200, {"Content-Type": "text/event-stream"}, lines=lines))
        srv = self.server(session)
        self.request(srv, path="/v1/chat", stream=True)
        self.assertTrue(session.calls[0]["stream"])
        self.assertEqual(
            self.files(), [f"{RID}-000000.json", f"{RID}-000001.json", f"{RID}-done.json", f"{RID}-meta.json"]
        )
        self.assertEqual((self.queue / f"responses/{RID}-000001.json").read_text(), '{"n": 2}')
        meta = json.loads((self.queue / f"responses/{RID}-meta.json").read_text())
        self.assertEqual(meta["status_code"], 200)
        self.assertNotIn("body", meta)

    def test_non_sse_reply_puts_the_body_in_the_meta_file(self):
        session = FakeSession(FakeResponse(429, {"Content-Type": "application/json"}, '{"error": "slow down"}'))
        srv = self.server(session)
        self.request(srv, path="/v1/chat", stream=True)
        self.assertEqual(self.files(), [f"{RID}-done.json", f"{RID}-meta.json"])
        meta = json.loads((self.queue / f"responses/{RID}-meta.json").read_text())
        self.assertEqual((meta["status_code"], meta["body"]), (429, '{"error": "slow down"}'))


class TestRequestId(ServerTestCase):
    """The id names the response files and comes from the client side."""

    def files(self):
        return sorted(p.relative_to(self.queue.parent).as_posix() for p in self.queue.parent.rglob("*") if p.is_file())

    def setUp(self):
        super().setUp()
        # The queue in a folder of its own, so a file written next to it shows.
        self.queue = self.queue / "queue"

    def test_ids_that_could_leave_responses_are_refused(self):
        session = FakeSession()
        srv = self.server(session)
        bad_ids = [
            "../escaped",
            "../../escaped",
            str(self.queue.parent / "absolute"),
            "sub/dir",
            "sub\\dir",
            "..",
            "CON",
            "",
            RID + "/../x",
            RID.replace("-", ""),
            RID + "0",
            123,
            None,
            ["list"],
        ]
        for bad in bad_ids:
            for stream in (False, True):
                with self.subTest(id=bad, stream=stream):
                    req = srv.requests_dir / "r.json"
                    req.write_text(json.dumps({"id": bad, "path": "/v1/chat", "stream": stream}))
                    srv.process_request(req)
                    self.assertEqual(self.files(), ["queue/requests/r.json"])
        self.assertEqual(session.calls, [])

    def test_missing_id_or_not_an_object(self):
        srv = self.server()
        for data in ({"path": "/v1/chat"}, ["not", "an", "object"], "text"):
            with self.subTest(data=data):
                req = srv.requests_dir / "r.json"
                req.write_text(json.dumps(data))
                srv.process_request(req)
                self.assertEqual(self.files(), ["queue/requests/r.json"])

    def test_a_uuid_in_capitals_is_accepted(self):
        srv = self.server()
        self.request(srv, id=RID.upper(), path="/v1/chat")
        self.assertTrue((self.queue / "responses" / f"{RID.upper()}.json").exists())


class TestQueue(ServerTestCase):
    def test_each_request_file_is_processed_once(self):
        srv = self.server()
        submitted = []
        srv.executor.submit = lambda fn, path: submitted.append(path.name)
        (srv.requests_dir / "a.json").write_text("{}")
        (srv.requests_dir / "b.tmp").write_text("{}")
        srv.scan_and_process()
        srv.scan_and_process()
        self.assertEqual(submitted, ["a.json"])

    def test_cleanup_stale_removes_only_old_files(self):
        srv = self.server()
        old = srv.responses_dir / "old.json"
        new = srv.requests_dir / "new.json"
        old.write_text("{}")
        new.write_text("{}")
        os.utime(old, (0, 0))
        srv.cleanup_stale(max_age_seconds=3600)
        self.assertFalse(old.exists())
        self.assertTrue(new.exists())


if __name__ == "__main__":
    unittest.main()
