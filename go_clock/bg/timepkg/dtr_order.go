package time

import (
	"runtime"
	"sync/atomic"
	"syscall"
)

// Gedeelde volgorde van achtergrond-goroutines en verbindingen (scheduler-volgorde). Elke gedeelde stap is een beurt:
//   - DtrSyncAuto(fn): de beurt-id is afgeleid van de goroutine. Achtergrond-goroutine: haar bg-id. Verbinding (net/http
//     overlay): 1000 + volgnummer van de verbinding (<slot>/<port>.idx bij replay).
//   - DtrSync(id, fn): vaste id (PoC 2).
// Opname via de recorder: de beurt wordt als UDP-bericht "DTRSYNC b<id>" of "DTRSYNC c<fd>" verstuurd, binnen de beurt,
// zodat de recorder de volgorde vastlegt. replay.py zet die om in DTR_ORDER_FILE (beurt-id's, 8 bytes per stuk).
// Replay (DTR_ORDER_FILE): een beurt mag pas als het id het volgende in het bestand is.
// Zonder recorder en zonder DTR_ORDER_FILE voert DtrSync fn gewoon uit (PoC: DTR_BG_MODE=rec schrijft het bestand zelf).
// Uitputting van de volgorde (replay doet meer beurten dan de opname) geeft een panic, geen stille terugval.

var (
	dtrTurn    uint32
	dtrOrdInit bool
	dtrOrdOn   bool
	dtrOrdRec  bool
	dtrOrdFd   = -1
	dtrOrd     []int64
	dtrOrdPos  int
)

func dtrTurnLock() {
	for !atomic.CompareAndSwapUint32(&dtrTurn, 0, 1) {
		runtime.Gosched()
	}
}

func dtrTurnUnlock() {
	atomic.StoreUint32(&dtrTurn, 0)
}

// dtrOrdLoad: eenmaal, binnen het beurt-slot.
func dtrOrdLoad() {
	dtrOrdInit = true
	dtrBgEnv()
	if dtrRec {
		return // opname via de recorder
	}
	p, ok := syscall.Getenv("DTR_ORDER_FILE")
	if !ok || p == "" {
		return
	}
	if dtrBgRec {
		fd, err := syscall.Open(p, syscall.O_WRONLY|syscall.O_CREAT|syscall.O_TRUNC, 0644)
		if err != nil {
			return
		}
		dtrOrdFd, dtrOrdRec, dtrOrdOn = fd, true, true
		return
	}
	raw := dtrReadAll(p)
	for i := 0; i+8 <= len(raw); i += 8 {
		dtrOrd = append(dtrOrd, dtrDec(raw[i:]))
	}
	dtrOrdOn = true
}

// dtrSyncWith voert fn uit op het moment dat id aan de beurt is; rec is de tekst voor de recorder.
func dtrSyncWith(id int64, rec string, fn func()) {
	if dtrCoordActive() {
		dtrSyncCoord(id, fn)
		return
	}
	for {
		dtrTurnLock()
		if !dtrOrdInit {
			dtrOrdLoad()
		}
		if dtrRec {
			dtrSendMsg("DTRSYNCB " + rec + "\n") // begin van de beurt: de recorder ziet het I/O binnen de beurt
			fn()
			dtrSendMsg("DTRSYNC " + rec + "\n")
			dtrTurnUnlock()
			return
		}
		if !dtrOrdOn {
			fn()
			dtrTurnUnlock()
			return
		}
		if dtrOrdRec {
			fn()
			var b [8]byte
			dtrPut(b[:], id)
			syscall.Write(dtrOrdFd, b[:])
			dtrTurnUnlock()
			return
		}
		if dtrOrdPos >= len(dtrOrd) {
			dtrTurnUnlock()
			panic("dtr_order: volgorde uitgeput bij beurt van id " + dtrItoa(id) + " (replay divergeert van opname)")
		}
		if dtrOrd[dtrOrdPos] == id {
			fn()
			dtrOrdPos++
			dtrTurnUnlock()
			return
		}
		dtrTurnUnlock()
		runtime.Gosched()
	}
}

// DtrSync voert fn uit op het moment dat id aan de beurt is (vaste id, PoC 2).
func DtrSync(id int, fn func()) {
	dtrInitOnce()
	dtrSyncWith(int64(id), "b"+dtrItoa(int64(id)), fn)
}

// DtrSyncAuto voert fn uit op het moment dat de goroutine aan de beurt is; de id volgt uit de goroutine (zie boven).
// Een goroutine zonder binding (geen bg, geen verbinding) voert fn gewoon uit: geen volgorde voor die stap.
func DtrSyncAuto(fn func()) {
	dtrInitOnce()
	dtrAcquire()
	c := dtrConns[dtrGoid()]
	if c == nil {
		dtrRelease()
		fn()
		return
	}
	var id int64
	var rec string
	if c.bg {
		id = int64(c.port)
		rec = "b" + dtrItoa(int64(c.port))
	} else {
		rec = "c" + dtrItoa(int64(c.fd))
		if !c.idxOK { // alleen replay: bij opname is er geen idx-bestand en is de waarde niet nodig
			c.idx = dtrReadIdx(c.port)
			c.idxOK = true
		}
		id = 1000 + int64(c.idx)
	}
	dtrRelease()
	dtrSyncWith(id, rec, fn)
}

// Coördinator (replay over services heen, DTR_SYNC_ADDR gezet): de beurt wordt bij de coördinator aangevraagd
// (WANT svc id), pas uitgevoerd als die GO stuurt, en daarna met DONE vrijgegeven. Zie replay_cluster.py (SyncCoord).
// Alleen replay: bij opname en zonder coördinator blijft het hierboven.
var (
	dtrCoordInit bool
	dtrCoordOn   bool
	dtrCoordSock = -1
	dtrCoordAddr syscall.SockaddrInet4
	dtrCoordSvc  int64
	dtrCoordGo   = map[int64]int{} // ontvangen GO's per beurt-id, nog niet door een beurt opgehaald (onder dtrAcquire)
)

// dtrParseAddr leest "a.b.c.d:poort".
func dtrParseAddr(addr string) (ip [4]byte, port int) {
	idx, val := 0, 0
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
	return
}

// dtrCoordActive: laadt de coördinator-omgeving eenmaal en zegt of die aan staat.
func dtrCoordActive() bool {
	dtrInitOnce() // neemt zelf het slot: vóór dtrAcquire, het slot is niet herintrant
	dtrAcquire()
	defer dtrRelease()
	if !dtrCoordInit {
		dtrCoordInit = true
		a, ok := syscall.Getenv("DTR_SYNC_ADDR")
		if !ok || a == "" || dtrRec {
			return false
		}
		ip, port := dtrParseAddr(a)
		dtrCoordAddr = syscall.SockaddrInet4{Port: port, Addr: ip}
		if s, ok := syscall.Getenv("DTR_SYNC_SVC"); ok {
			for i := 0; i < len(s); i++ {
				dtrCoordSvc = dtrCoordSvc*10 + int64(s[i]-'0')
			}
		}
		fd, err := syscall.Socket(syscall.AF_INET, syscall.SOCK_DGRAM, 0)
		if err != nil {
			return false
		}
		if syscall.Bind(fd, &syscall.SockaddrInet4{Port: 0, Addr: [4]byte{127, 0, 0, 1}}) != nil {
			syscall.Close(fd)
			return false
		}
		syscall.SetNonblock(fd, true)
		dtrCoordSock, dtrCoordOn = fd, true
	}
	return dtrCoordOn
}

// dtrSyncCoord: WANT, wachten op GO, de beurt uitvoeren, DONE.
func dtrSyncCoord(id int64, fn func()) {
	msg := []byte("WANT " + dtrItoa(dtrCoordSvc) + " " + dtrItoa(id))
	syscall.Sendto(dtrCoordSock, msg, 0, &dtrCoordAddr)
	buf := make([]byte, 64)
	for {
		dtrAcquire()
		if dtrCoordGo[id] > 0 {
			dtrCoordGo[id]--
			dtrRelease()
			break
		}
		dtrRelease()
		n, _, err := syscall.Recvfrom(dtrCoordSock, buf, 0)
		if err == nil && n > 0 {
			// "GO <svc> <id>": de laatste getallen zijn het id
			var got int64
			for i := 0; i < n; i++ {
				if buf[i] == ' ' {
					got = 0
					continue
				}
				if buf[i] >= '0' && buf[i] <= '9' {
					got = got*10 + int64(buf[i]-'0')
				}
			}
			dtrAcquire()
			dtrCoordGo[got]++
			dtrRelease()
			continue
		}
		runtime.Gosched()
	}
	dtrTurnLock()
	fn()
	dtrTurnUnlock()
	done := []byte("DONE " + dtrItoa(dtrCoordSvc) + " " + dtrItoa(id))
	syscall.Sendto(dtrCoordSock, done, 0, &dtrCoordAddr)
}
