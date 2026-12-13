# Go clock overlays

Go reads the time through the vDSO without libc, so the `LD_PRELOAD` clock shim does not see it. These overlays patch
the Go standard library at build time with `go build -overlay overlay.json`; the application and the installed Go
toolchain stay unchanged. Tested with Go 1.24.4. Background and design: [docs/how-it-works.md](../../docs/how-it-works.md),
sections 11 and 12.

## The Date header (`server.go`, `dtr_date.go`)

`net/http` takes the `Date` header from `dtrDateNow`. During replay (`DTR_DATE_FILE` set by the replay) the service gets
the recorded second per client port; otherwise it is the real clock.

## time.Now() in application code (`time_dtr/`)

`time_dtr/dtr_clock.go` (a new file in package `time`) and `time_dtr/time.go.patched` (one line changed in `Now()`:
`runtimeNow()` becomes `dtrNow()`). Clock values belong to a connection, not to an order across goroutines:

- `net/http` (`server.go`, `dtrBind` in `conn.serve`) binds the goroutine that serves a connection to that connection
  (`time.DtrBindConn`, with the raw fd and the client port) and unbinds it when the connection closes.
- Recording (`DTR_TAG_ADDR` set): every clock read by application code (functions with the prefix `main.`, configurable
  with `DTR_CLOCK_PKG`) goes as the UDP message `DTRCLK <fd> <sec> <nsec> <mono>` to the recorder. `sessions_of` in
  `replay.py` attaches it to the connection.
- Replay (`DTR_CLOCK_SLOT_DIR` set by `replay.py` and `replay_cluster.py`): the recorded values per replay client port
  are in a file (`ClockSlots`); the service reads them when the connection is bound and returns them in order.

Outside a connection and for the standard library the real clock is used.

Build: `go build -overlay overlay2.json -o gotime timepkg/main.go` (`overlay2.json` points to paths on the test machine).

Tested with the kernel recorder and replay (headers and the time in the body are compared): 20 sequential requests
identical; four waves of 10 concurrent requests, three runs, 40 of 40 identical every time; cluster replay identical.
An earlier version used one global clock order across goroutines, and two concurrent requests swapped their time
values; that is why values belong to connections now.

End-to-end test `race/` (the Go race demo with `time.Now()` in the body, two services, `THREADED=1`, Redis): 60 requests
with 60 of 60 outgoing and 30 of 30 incoming identical; 100 requests with 200 of 200 Redis requests in order.

## Background goroutines and turns (`bg/`)

`bg/timepkg/` extends `time_dtr/` with:

- `time.DtrBindBg(id)`: a goroutine that serves no connection gets its own clock stream (`dtr_bg.go`).
- `time.DtrSync(id, fn)` and `time.DtrSyncAuto(fn)`: shared steps ("turns"); recording stores their order, replay
  repeats it, within one service through `DTR_ORDER_FILE` and across services through the coordinator in
  `replay_cluster.py` (`dtr_order.go`).
- Reading more clock values or turns than were recorded panics instead of silently falling back to the real clock.
- A cheap goroutine id: `bg/runtimepkg/dtr_goid.go` adds `runtime.DtrGoid()`. `bg/timepkg/dtr_clock.go` requires it;
  without that line in the overlay JSON it does not compile.

Overlay files: `bg/overlay.json` (time and runtime) and `bg/overlay3.json` (also `net/http`); the paths point to
`/root/bgclock` on the test machine.

Test services in `bg/`:

| Folder | What it tests |
|---|---|
| `app/` | One background goroutine, clock values in the response body, scheduler log |
| `app2/` | Two background goroutines with a shared list, global order (`DtrSync`) |
| `app3/` | The same, replayed by `replay_cluster.py` from a kernel recording |
| `app4/` | The Go Redis race with background goroutines, sequential and threaded |
| `app5/` | Two or three services that share a Redis counter from background goroutines (coordinator) |
| `app6/` | Incoming TLS with the Go tag layer |
| `bench/` | Cost of `time.Now()` per variant |

On a test machine (copy of `bg/` to `/root/bgclock`): `./build_all.sh` builds all test services and `./regress_all.sh`
runs everything with negative controls. Last green on two machines with kernel 6.12.118 and one with 6.1.0-47.

Cost per `time.Now()`: a goroutine that is not bound about 51 ns (plain Go: 43 ns), a background goroutine about
0.6 µs, during recording about 5 µs (one UDP message per call).
