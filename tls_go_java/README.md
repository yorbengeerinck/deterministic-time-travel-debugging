# TLS recording for Go and Python asyncio

Tools and measurements for programs that do not use libssl on the socket. Results are in
[docs/development-log.md](../docs/development-log.md), under "TLS for Go, Python asyncio and Java". Java has its own
agent in [tls_java_agent/](../tls_java_agent/).

## Folders

- `go/tag/tag.go`: wrapper around `tls.Conn`. Sends `DTRTLS`, `DTRPLAIN R/S` and `DTRTAG` to the recorder, like
  `node_tag.js`. Only active with `TAG=1`.
- `go/svc/main.go`: race service in Go (HTTPS to the client, TLS to Redis, not threaded).
- `rec_go.sh`: recording plus cluster replay plus single-service replay. `N=30 sh rec_go.sh` or `N=200 sh rec_go.sh`.
- `py/dtrtag.py`: hooks `asyncio.sslproto.SSLProtocol` and `ssl.SSLObject.read/write` (plaintext and labels).
- `py/sitecustomize.py`: loads `dtrtag` when recording (`PYTHONPATH=py TAG=1`).
- `py/svc.py`: race service in asyncio. The only change to the service: `dtrtag.tag_request(writer)` in the handler.
- `rec_py.sh`: recording plus replay for asyncio. Same usage as `rec_go.sh`.

## Usage

Everything runs on a Linux test machine in `/root/tls_go_java`. Own ports: Redis 6412 (plain) and 6413 (TLS), services
8601/8602 (Go) and 8611/8612 (Python). Recorder, replay and client are copied from `/root/replay`. The scripts create
their own test certificate (in `certs/`, with a SAN); Go refuses a certificate that only has a CN.
