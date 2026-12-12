package time

import (
	"runtime"
	"sync/atomic"
	"syscall"
)

// Overlay voor het time-pakket (go build -overlay). Vervangt de klok in Now().
//
// Alleen aanroepen vanuit de app (functies waarvan de naam met dtrPkg begint) tellen mee. Elke goroutine die een
// verbinding bedient, koppelt zich via DtrBindConn (net/http overlay) aan die verbinding. De klokwaarden horen dus
// bij een verbinding, niet bij de volgorde over goroutines heen:
//   - opname (DTR_TAG_ADDR gezet): elke aanroep wordt als UDP-bericht "DTRCLK <fd> <sec> <nsec> <mono>" naar de
//     kernel-recorder gestuurd. sessions_of in replay.py hangt ze aan de verbinding met die fd.
//   - replay (DTR_CLOCK_SLOT_DIR gezet): per verbinding staan de opgenomen waarden in <dir>/<clientpoort> (ClockSlots
//     in replay.py). Bij het binden van de verbinding wordt dat bestand gelezen, en elke aanroep krijgt de volgende.
// Buiten een verbinding, en voor de stdlib, blijft de echte klok.

type dtrConn struct {
	port, fd int
	vals     []int64 // replay: triples sec, nsec, mono
	pos      int
	loaded   bool
	bg       bool // achtergrond-goroutine (dtr_bg.go): port is dan het bg-id, geen verbinding
	wfd      int  // bg-opname: bestand met de klokwaarden van deze goroutine
	idx      int  // replay: volgnummer van de verbinding (<slot>/<port>.idx), voor de beurt-id van DtrSyncAuto
	idxOK    bool
}

var (
	dtrLock   uint32
	dtrInited bool
	dtrRec    bool
	dtrSlot   string
	dtrUDP    = -1
	dtrAddr   syscall.SockaddrInet4
	dtrConns  = map[int64]*dtrConn{} // goroutine-id -> verbinding
	dtrPkg    = "main."
)

func dtrAcquire() {
	for !atomic.CompareAndSwapUint32(&dtrLock, 0, 1) {
	}
}

func dtrRelease() {
	atomic.StoreUint32(&dtrLock, 0)
}

func dtrItoa(v int64) string {
	if v == 0 {
		return "0"
	}
	neg := v < 0
	if neg {
		v = -v
	}
	var b [24]byte
	i := len(b)
	for v > 0 {
		i--
		b[i] = byte('0' + v%10)
		v /= 10
	}
	if neg {
		i--
		b[i] = '-'
	}
	return string(b[i:])
}

func dtrDec(b []byte) int64 {
	var v uint64
	for i := 7; i >= 0; i-- {
		v = v<<8 | uint64(b[i])
	}
	return int64(v)
}

// dtrInitOnce: omgeving lezen (eenmaal). Houdt het slot niet vast; aanroeper moet dat ook niet doen.
func dtrInitOnce() {
	dtrAcquire()
	defer dtrRelease()
	if dtrInited {
		return
	}
	dtrInited = true
	if p, ok := syscall.Getenv("DTR_CLOCK_PKG"); ok && p != "" {
		dtrPkg = p
	}
	if s, ok := syscall.Getenv("DTR_CLOCK_SLOT_DIR"); ok && s != "" {
		dtrSlot = s
	}
	if addr, ok := syscall.Getenv("DTR_TAG_ADDR"); ok && addr != "" && dtrSlot == "" {
		// "a.b.c.d:poort"
		var ip [4]byte
		val, idx, port := 0, 0, 0
		i := 0
		for ; i < len(addr) && idx < 4; i++ {
			c := addr[i]
			if c == '.' || c == ':' {
				ip[idx] = byte(val)
				idx++
				val = 0
				if c == ':' {
					break
				}
				continue
			}
			val = val*10 + int(c-'0')
		}
		for i++; i < len(addr); i++ {
			port = port*10 + int(addr[i]-'0')
		}
		fd, err := syscall.Socket(syscall.AF_INET, syscall.SOCK_DGRAM, 0)
		if err == nil {
			dtrUDP = fd
			dtrAddr = syscall.SockaddrInet4{Port: port, Addr: ip}
			dtrRec = true
		}
	}
}

// dtrGoid: het goroutine-id van de huidige goroutine.
func dtrGoid() int64 {
	return runtime.DtrGoid() // runtime-overlay (runtimepkg/dtr_goid.go); runtime.Stack was ongeveer 1 µs per aanroep
}

// DtrBindConn wordt door net/http aangeroepen als een verbinding wordt bediend (in die goroutine).
func DtrBindConn(port, fd int) {
	dtrInitOnce()
	dtrAcquire()
	dtrConns[dtrGoid()] = &dtrConn{port: port, fd: fd}
	dtrRelease()
}

// DtrUnbindConn wordt aangeroepen als de goroutine de verbinding afsluit (net/http, aan het eind van conn.serve).
func DtrUnbindConn() {
	dtrAcquire()
	delete(dtrConns, dtrGoid())
	dtrRelease()
}

// dtrAppCaller: is de eerste aanroeper buiten package time een app-functie (naam begint met dtrPkg)?
func dtrAppCaller() bool {
	pcs := make([]uintptr, 16)
	n := runtime.Callers(3, pcs)
	frames := runtime.CallersFrames(pcs[:n])
	for {
		f, more := frames.Next()
		if len(f.Function) < 5 || f.Function[:5] != "time." {
			if len(f.Function) < len(dtrPkg) {
				return false
			}
			return f.Function[:len(dtrPkg)] == dtrPkg
		}
		if !more {
			return false
		}
	}
}

func dtrLoadSlot(port int) []int64 {
	path := dtrSlot + "/" + dtrItoa(int64(port))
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
	var vals []int64
	for i := 0; i+8 <= len(raw); i += 8 {
		vals = append(vals, dtrDec(raw[i:]))
	}
	return vals
}

func dtrSend(fd int, s int64, n int32, m int64) {
	msg := []byte("DTRCLK " + dtrItoa(int64(fd)) + " " + dtrItoa(s) + " " + dtrItoa(int64(n)) + " " + dtrItoa(m) + "\n")
	syscall.Sendto(dtrUDP, msg, 0, &dtrAddr)
}

// dtrNow vervangt runtimeNow in Now().
func dtrNow() (int64, int32, int64) {
	// Eerst de binding opzoeken (goroutine-id): een niet-gebonden goroutine krijgt de echte klok, en dan is de
	// (duurdere) controle op de aanroeper niet nodig. Dat scheelt de kosten van dtrAppCaller bij elke andere aanroep.
	dtrInitOnce()
	dtrAcquire()
	defer dtrRelease()
	c := dtrConns[dtrGoid()]
	if c == nil {
		return runtimeNow()
	}
	if !dtrAppCaller() {
		return runtimeNow()
	}
	if c.bg {
		return dtrNowBg(c)
	}
	if dtrSlot != "" {
		if !c.loaded {
			c.vals = dtrLoadSlot(c.port)
			c.loaded = true
		}
		if c.pos+3 <= len(c.vals) {
			s, n, m := c.vals[c.pos], c.vals[c.pos+1], c.vals[c.pos+2]
			c.pos += 3
			return s, int32(n), m
		}
		return runtimeNow()
	}
	s, n, m := runtimeNow()
	if dtrRec && c.fd >= 0 {
		dtrSend(c.fd, s, n, m)
	}
	return s, n, m
}
