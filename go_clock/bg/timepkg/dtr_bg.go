package time

import "syscall"

// Achtergrond-goroutines (geen verbinding). Elke goroutine die DtrBindBg(id) aanroept, krijgt een eigen klokstroom:
// de k-de klokaanroep van die goroutine hoort bij waarde k (volgorde binnen de goroutine, niet over goroutines heen).
//   - opname via de recorder (DTR_TAG_ADDR gezet, zoals bij verbindingen): elke waarde gaat als UDP-bericht
//     "DTRCLK bg<id> <sec> <nsec> <mono>" naar de recorder. replay.py zet die om in de klokstroom bg<id>.
//   - opname zonder recorder (DTR_BG_DIR + DTR_BG_MODE=rec, de PoC): 24 bytes per waarde achter <DTR_BG_DIR>/bg<id>.
//   - replay (DTR_BG_DIR, DTR_BG_MODE niet rec): de waarden komen uit <DTR_BG_DIR>/bg<id>, in volgorde.
// De volgorde tussen goroutines en verbindingen staat in dtr_order.go.
// Uitputting van de klokstroom geeft een panic (zie dtrNowBg).

var (
	dtrBgInit bool
	dtrBgDir  string
	dtrBgRec  bool
)

// dtrBgEnv leest de omgeving eenmaal. Aanroeper houdt het slot vast.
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

// DtrBindBg wordt in de achtergrond-goroutine zelf aangeroepen, vóór de eerste klokaanroep.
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

// dtrSendMsg: een UDP-bericht naar de recorder (zelfde kanaal als DTRCLK van verbindingen).
func dtrSendMsg(msg string) {
	syscall.Sendto(dtrUDP, []byte(msg), 0, &dtrAddr)
}

// dtrNowBg: aanroep binnen het slot (vanuit dtrNow).
func dtrNowBg(c *dtrConn) (int64, int32, int64) {
	if dtrRec { // opname via de recorder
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
		// De replay klokt meer dan de opname: de app wijkt af van de opname. Stil doorgaan met de echte klok
		// zou de fout verbergen.
		panic("dtr_bg: klokstroom van bg " + dtrItoa(int64(c.port)) + " uitgeput (replay divergeert van opname)")
	}
	s, n, m := c.vals[c.pos], c.vals[c.pos+1], c.vals[c.pos+2]
	c.pos += 3
	return s, int32(n), m
}

// dtrReadIdx: het volgnummer van de verbinding met deze replay-clientpoort (<slot>/<port>.idx), -1 als er geen is.
// Aanroeper houdt het slot vast.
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
