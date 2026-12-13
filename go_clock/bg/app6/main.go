// Service for the cluster replay (replay_cluster.py): two background goroutines that fill a shared list with their id
// and time.Now(), and an HTTP handler that returns a hash of that list. All shared steps go through
// time.DtrSyncAuto, so that the recorder records the order of the turns and the replay repeats it.
//
// Build (on the test machine): go build -tags dtr -overlay overlay.json -o bgsvc .   (overlay: time + net/http, see run_cluster.sh)
package main

import (
	"crypto/tls"
	"net"

	"bgtls/tag"
	"fmt"
	"hash/fnv"
	"net/http"
	"os"
	"strconv"
	"sync"
	"time"
)

type tick struct {
	id int
	t  time.Time
}

var (
	mu    sync.Mutex
	ticks []tick
)

func envInt(name string, def int) int {
	if v, err := strconv.Atoi(os.Getenv(name)); err == nil {
		return v
	}
	return def
}

func bg(id, n int, sleep time.Duration) {
	time.DtrBindBg(id)
	for i := 0; i < n; i++ {
		time.DtrSyncAuto(func() {
			t := time.Now()
			mu.Lock()
			ticks = append(ticks, tick{id, t})
			mu.Unlock()
		})
		time.Sleep(sleep)
	}
}

func handle(w http.ResponseWriter, r *http.Request) {
	var out string
	time.DtrSyncAuto(func() {
		mu.Lock()
		defer mu.Unlock()
		h := fnv.New64a()
		for _, e := range ticks {
			h.Write([]byte(strconv.Itoa(e.id) + " " + strconv.FormatInt(e.t.UnixNano(), 10) + "\n"))
		}
		seq := ""
		for i := len(ticks) - 24; i < len(ticks); i++ {
			if i >= 0 {
				seq += strconv.Itoa(ticks[i].id)
			}
		}
		out = fmt.Sprintf("n=%d hash=%016x laatste=%s", len(ticks), h.Sum64(), seq)
	})
	fmt.Fprintln(w, out)
}

func main() {
	n := envInt("BG_TICKS", 200)
	sleep := time.Duration(envInt("BG_SLEEP_US", 1000)) * time.Microsecond
	go bg(1, n, sleep)
	go bg(2, n, sleep)
	cert, err := tls.LoadX509KeyPair("cert.pem", "key.pem")
	if err != nil {
		panic(err)
	}
	ln, err := net.Listen("tcp", "127.0.0.1:"+os.Args[1])
	if err != nil {
		panic(err)
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/", handle)
	http.Serve(tag.Listener{Listener: ln, Cfg: &tls.Config{Certificates: []tls.Certificate{cert}}}, mux)
}
