package http

import (
	"encoding/binary"
	"net"
	"os"
	"syscall"
	"time"
)

// dtrBind koppelt de goroutine die deze verbinding bedient aan de klok-overlay (time/dtr_clock.go). De ruwe fd
// komt via SyscallConn zonder dup (zodat de fd niet verandert).
func dtrBind(conn net.Conn) {
	tcp, ok := conn.RemoteAddr().(*net.TCPAddr)
	if !ok {
		return
	}
	fd := -1
	if sc, ok := conn.(syscall.Conn); ok {
		if rc, err := sc.SyscallConn(); err == nil {
			rc.Control(func(f uintptr) { fd = int(f) })
		}
	}
	time.DtrBindConn(tcp.Port, fd)
}

// dtrUnbind: het einde van de verbinding (zelfde goroutine als dtrBind).
func dtrUnbind() {
	time.DtrUnbindConn()
}

// dtrDateNow: bij de replay (DTR_DATE_FILE gezet, zie replay.py DateSlots) de opgenomen Date-seconde voor deze
// clientpoort; anders de echte klok (opname en gewone run).
func dtrDateNow(addr net.Addr) time.Time {
	path := os.Getenv("DTR_DATE_FILE")
	tcp, ok := addr.(*net.TCPAddr)
	if path == "" || !ok {
		return time.Now()
	}
	f, err := os.Open(path)
	if err != nil {
		return time.Now()
	}
	defer f.Close()
	var b [8]byte
	if _, err := f.ReadAt(b[:], int64(8*tcp.Port)); err != nil {
		return time.Now()
	}
	sec := int64(binary.LittleEndian.Uint64(b[:]))
	if sec <= 0 {
		return time.Now()
	}
	return time.Unix(sec, 0).UTC()
}
