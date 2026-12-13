package time

import (
	"runtime"
	"sync/atomic"
	"syscall"
)

// Shared order of background goroutines and connections (scheduler order). Every shared step is a turn:
//   - DtrSyncAuto(fn): the turn id follows from the goroutine. Background goroutine: its bg id. Connection (net/http
//     overlay): 1000 + number of the connection (<slot>/<port>.idx during replay).
//   - DtrSync(id, fn): fixed id (PoC 2).
// Recording through the recorder: the turn is sent as the UDP message "DTRSYNC b<id>" or "DTRSYNC c<fd>" inside the
// turn, so that the recorder records the order. replay.py turns it into DTR_ORDER_FILE (turn ids, 8 bytes each).
// Replay (DTR_ORDER_FILE): a turn may only run when its id is the next one in the file.
// Without recorder and without DTR_ORDER_FILE, DtrSync just runs fn (PoC: DTR_BG_MODE=rec writes the file itself).
// Running out of the order (replay does more turns than the recording) panics, no silent fallback.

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

// dtrOrdLoad: once, inside the turn lock.
func dtrOrdLoad() {
	dtrOrdInit = true
	dtrBgEnv()
	if dtrRec {
		return // recording through the recorder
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

// dtrSyncWith runs fn at the moment id has its turn; rec is the text for the recorder.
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
			dtrSendMsg("DTRSYNCB " + rec + "\n") // start of the turn: the recorder sees the I/O inside the turn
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
			panic("dtr_order: order exhausted at turn of id " + dtrItoa(id) + " (replay diverges from recording)")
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

// DtrSync runs fn at the moment id has its turn (fixed id, PoC 2).
func DtrSync(id int, fn func()) {
	dtrInitOnce()
	dtrSyncWith(int64(id), "b"+dtrItoa(int64(id)), fn)
}

// DtrSyncAuto runs fn when the goroutine has its turn; the id follows from the goroutine (see above).
// A goroutine without a binding (no bg, no connection) just runs fn: no order for that step.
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
		if !c.idxOK { // replay only: during recording there is no idx file and the value is not needed
			c.idx = dtrReadIdx(c.port)
			c.idxOK = true
		}
		id = 1000 + int64(c.idx)
	}
	dtrRelease()
	dtrSyncWith(id, rec, fn)
}

// Coordinator (replay across services, DTR_SYNC_ADDR set): the turn is requested from the coordinator
// (WANT svc id), only run when it sends GO, and then released with DONE. See replay_cluster.py (SyncCoord).
// Replay only: during recording and without coordinator the code above applies.
var (
	dtrCoordInit bool
	dtrCoordOn   bool
	dtrCoordSock = -1
	dtrCoordAddr syscall.SockaddrInet4
	dtrCoordSvc  int64
	dtrCoordGo   = map[int64]int{} // GOs received per turn id, not yet picked up by a turn (under dtrAcquire)
)

// dtrParseAddr reads "a.b.c.d:port".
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

// dtrCoordActive: loads the coordinator environment once and says whether it is on.
func dtrCoordActive() bool {
	dtrInitOnce() // takes the lock itself: before dtrAcquire, the lock is not reentrant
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

// dtrSyncCoord: WANT, wait for GO, run the turn, DONE.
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
			// "GO <svc> <id>": the last numbers are the id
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
