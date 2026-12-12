# TLS-opname voor Go, Python asyncio en Java

Dit zijn de hulpmiddelen en metingen voor programma's die geen libssl op de socket gebruiken. De resultaten staan in
PUBLICATIE_PLAN.md, onder "TLS voor Go, Python asyncio en Java".

## Mappen

- `go/tag/tag.go`: wrapper rond tls.Conn. Stuurt DTRTLS, DTRPLAIN R/S en DTRTAG naar de recorder, net als node_tag.js.
  Alleen actief met TAG=1.
- `go/svc/main.go`: race-service in Go (HTTPS naar de client, TLS naar Redis, niet-threaded).
- `rec_go.sh`: opname plus cluster-replay plus enkele replay. `N=30 sh rec_go.sh` of `N=200 sh rec_go.sh`.
- `py/dtrtag.py`: haakt in op asyncio.sslproto.SSLProtocol en ssl.SSLObject.read/write (klare tekst en labels).
- `py/sitecustomize.py`: laadt dtrtag bij de opname (PYTHONPATH=py TAG=1).
- `py/svc.py`: race-service in asyncio. Enige service-ingreep: `dtrtag.tag_request(writer)` in de handler.
- `rec_py.sh`: opname plus replay voor asyncio. Zelfde gebruik als rec_go.sh.
- `java/`: leeg. Java is niet gedaan (zie PUBLICATIE_PLAN.md).

## Gebruik

Alles draait op de VM in /root/tls_go_java. Eigen poorten: Redis 6412 (plain) en 6413 (TLS), services 8601/8602 (Go)
en 8611/8612 (Python). Recorder, replay en client worden gekopieerd uit /root/replay.
Het eigen testcertificaat (certs/, met SAN) wordt aangemaakt door de scripts; Go weigert het bestand in /root/replay
omdat dat alleen een CN heeft.
