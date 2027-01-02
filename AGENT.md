# Agent Guide — ai-fs-proxy

Two-script Python project (3.11+). Nothing to build, no package beyond `requests` (server side, locked in `uv.lock`).

The scripts are copied on their own to other machines, so each must stay a single file and the client stdlib only.

## Files

- `fs_proxy_server.py` — runs on the machine with network access; polls `<queue>/requests/` for JSON request files, forwards them to an OpenAI-compatible API, writes responses to `<queue>/responses/`
- `fs_proxy_client.py` — runs on the air-gapped machine; exposes a local HTTP server that serializes incoming requests as files and polls for response files

## Running

```bash
# Server (network-connected machine)
pip install requests
python fs_proxy_server.py --queue-dir /path/to/queue --api-base http://ai-host:11434/v1

# Client (air-gapped machine)
python fs_proxy_client.py --queue-dir /path/to/queue --port 8080
```

## Key constants (tune if needed)

| Constant          | File   | Default | Purpose                                               |
|-------------------|--------|---------|-------------------------------------------------------|
| `POLL_INTERVAL`   | both   | `0.3s`  | Polling frequency for new files                       |
| `MAX_WORKERS`     | server | `4`     | ThreadPoolExecutor concurrency cap                    |
| `REQUEST_TIMEOUT` | server | `120s`  | Upstream API call timeout                             |
| `REQUEST_TIMEOUT` | client | `300s`  | Max wait for a response (overridable via `--timeout`) |

## File protocol

- Requests: `<queue>/requests/<uuid>.json` (written atomically via `.tmp` rename)
- Non-streaming responses: `<queue>/responses/<uuid>.json`
- Streaming responses: `<queue>/responses/<uuid>-meta.json` (status + headers), then `<uuid>-000000.json`, `<uuid>-000001.json` … `<uuid>-done.json`
- Routing: first path segment matching an `--upstream NAME=URL` selects that upstream (prefix stripped); otherwise `--api-base`; otherwise 404. Per-upstream key from `FS_PROXY_KEY_<NAME>`
- Client-chosen URL: client maps `/fwd/<scheme>/<host>/<path>` to a full URL in the request's `url` field; server forwards only if it matches an `--allow-url` prefix (host may be `*.domain.com`; else 403), with no server key and no redirects
- Streaming with a non-SSE upstream reply (errors): `-meta.json` carries a `body` and no chunk files follow
- Errors from the server: HTTP 502 response envelope written to `<queue>/responses/<uuid>.json`

## Testing

Unit tests (stdlib `unittest`, upstream HTTP is faked):

```bash
uv run --locked python -m unittest discover -s tests
```

Quick smoke test with curl against a running client:

```bash
curl http://127.0.0.1:8080/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{"model":"llama3","messages":[{"role":"user","content":"Hello"}]}'
```

## Versions and releases

The version is in `pyproject.toml` and in `__version__` in both scripts; `tests/test_version.py` checks that they match. Note changes under `Unreleased` in `CHANGELOG.md`. The steps for a release are in the README, "Making a release".
