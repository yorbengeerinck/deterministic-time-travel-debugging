package http

import (
	"encoding/binary"
	"net"
	"os"
	"syscall"
	"time"
)

// dtrBind links the goroutine that serves this connection to the clock overlay (time/dtr_clock.go). The raw fd
// comes through SyscallConn without dup (so that the fd does not change).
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

// dtrUnbind: the end of the connection (same goroutine as dtrBind).
func dtrUnbind() {
	time.DtrUnbindConn()
}

// dtrDateNow: during replay (DTR_DATE_FILE set, see replay.py DateSlots) the recorded Date second for this
// client port; otherwise the real clock (recording and normal run).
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
