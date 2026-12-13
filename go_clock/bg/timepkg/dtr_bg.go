package time

import "syscall"

// Background goroutines (no connection). Every goroutine that calls DtrBindBg(id) gets its own clock stream: the
// k-th clock call of that goroutine belongs to value k (order within the goroutine, not across goroutines).
//   - recording through the recorder (DTR_TAG_ADDR set, as with connections): every value goes as the UDP message
//     "DTRCLK bg<id> <sec> <nsec> <mono>" to the recorder. replay.py turns it into the clock stream bg<id>.
//   - recording without recorder (DTR_BG_DIR + DTR_BG_MODE=rec, the PoC): 24 bytes per value appended to <DTR_BG_DIR>/bg<id>.
//   - replay (DTR_BG_DIR, DTR_BG_MODE not rec): the values come from <DTR_BG_DIR>/bg<id>, in order.
// The order between goroutines and connections is in dtr_order.go.
// Running out of the clock stream panics (see dtrNowBg).

var (
	dtrBgInit bool
	dtrBgDir  string
	dtrBgRec  bool
)

// dtrBgEnv reads the environment once. The caller holds the lock.
func dtrBgEnv() {
	if dtrBgInit {
		return
	}
	dtrBgInit = true
	if d, ok := syscall.Getenv("DTR_BG_DIR"); ok {
		dtrBgDir = d
	}
	if m, ok := syscall.Getenv("DTR_BG_MODE"); ok && m == "rec" {
		dtrBgRec = true
	}
}

// DtrBindBg is called in the background goroutine itself, before the first clock call.
func DtrBindBg(id int) {
	dtrInitOnce()
	dtrAcquire()
	defer dtrRelease()
	dtrBgEnv()
	c := &dtrConn{port: id, fd: -1, bg: true, wfd: -1}
	if dtrBgDir != "" && dtrBgRec && !dtrRec {
		if fd, err := syscall.Open(dtrBgDir+"/bg"+dtrItoa(int64(id)), syscall.O_WRONLY|syscall.O_CREAT|syscall.O_TRUNC, 0644); err == nil {
			c.wfd = fd
		}
	}
	dtrConns[dtrGoid()] = c
}

func dtrPut(b []byte, v int64) {
	for i := 0; i < 8; i++ {
		b[i] = byte(uint64(v) >> (8 * uint(i)))
	}
}

func dtrReadAll(path string) []byte {
	fd, err := syscall.Open(path, syscall.O_RDONLY, 0)
	if err != nil {
		return nil
	}
	defer syscall.Close(fd)
	var raw []byte
	buf := make([]byte, 4096)
	for {
		n, err := syscall.Read(fd, buf)
		if n <= 0 || err != nil {
			break
		}
		raw = append(raw, buf[:n]...)
	}
	return raw
}

// dtrSendMsg: a UDP message to the recorder (same channel as DTRCLK of connections).
func dtrSendMsg(msg string) {
	syscall.Sendto(dtrUDP, []byte(msg), 0, &dtrAddr)
}

// dtrNowBg: call inside the lock (from dtrNow).
func dtrNowBg(c *dtrConn) (int64, int32, int64) {
	if dtrRec { // recording through the recorder
		s, n, m := runtimeNow()
		dtrSendMsg("DTRCLK bg" + dtrItoa(int64(c.port)) + " " + dtrItoa(s) + " " + dtrItoa(int64(n)) + " " + dtrItoa(m) + "\n")
		return s, n, m
	}
	if dtrBgDir == "" {
		return runtimeNow()
	}
	if dtrBgRec {
		s, n, m := runtimeNow()
		if c.wfd >= 0 {
			var b [24]byte
			dtrPut(b[0:8], s)
			dtrPut(b[8:16], int64(n))
			dtrPut(b[16:24], m)
			syscall.Write(c.wfd, b[:])
		}
		return s, n, m
	}
	if !c.loaded {
		raw := dtrReadAll(dtrBgDir + "/bg" + dtrItoa(int64(c.port)))
		for i := 0; i+8 <= len(raw); i += 8 {
			c.vals = append(c.vals, dtrDec(raw[i:]))
		}
		c.loaded = true
	}
	if c.pos+3 > len(c.vals) {
		// The replay reads the clock more often than the recording: the application diverges from the recording.
		// Silently continuing with the real clock would hide the error.
		panic("dtr_bg: clock stream of bg " + dtrItoa(int64(c.port)) + " exhausted (replay diverges from recording)")
	}
	s, n, m := c.vals[c.pos], c.vals[c.pos+1], c.vals[c.pos+2]
	c.pos += 3
	return s, int32(n), m
}

// dtrReadIdx: the number of the connection with this replay client port (<slot>/<port>.idx), -1 if there is none.
// The caller holds the lock.
func dtrReadIdx(port int) int {
	if dtrSlot == "" {
		return -1
	}
	raw := dtrReadAll(dtrSlot + "/" + dtrItoa(int64(port)) + ".idx")
	v, n := 0, 0
	for _, b := range raw {
		if b < '0' || b > '9' {
			break
		}
		v = v*10 + int(b-'0')
		n++
	}
	if n == 0 {
		return -1
	}
	return v
}
