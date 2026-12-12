// Twee services (zelfde binary) die via Redis een gedeelde teller ophogen vanuit hun achtergrond-goroutines.
// Elke tik is een beurt (DtrSyncAuto): de INCR-waarde laat zien in welke volgorde de services over elkaar heen
// zijn geweest. Met de coördinator (replay over services heen) moet die volgorde bij replay identiek zijn.
// Gebruik: bgmulti PORT   (REDIS_PORT, BG_TICKS, BG_SLEEP_US)
package main

import (
	"bufio"
	"fmt"
	"hash/fnv"
	"net"
	"net/http"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

)

type tick struct {
	id int
	v  int64
	t  time.Time
}

var (
	mu    sync.Mutex
	ticks []tick
	rmu   sync.Mutex
	rconn net.Conn
	rr    *bufio.Reader
)

func redisINCR(key string) int64 {
	rmu.Lock()
	defer rmu.Unlock()
	if rconn == nil {
		c, err := net.Dial("tcp", "127.0.0.1:"+os.Getenv("REDIS_PORT"))
		if err != nil {
			panic(err)
		}
		rconn, rr = c, bufio.NewReader(c)
	}
	fmt.Fprintf(rconn, "*2\r\n$4\r\nINCR\r\n$%d\r\n%s\r\n", len(key), key)
	line, err := rr.ReadString('\n')
	if err != nil {
		panic(err)
	}
	v, _ := strconv.ParseInt(strings.TrimSpace(line[1:]), 10, 64)
	return v
}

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
			v := redisINCR("counter")
			t := time.Now()
			mu.Lock()
			ticks = append(ticks, tick{id, v, t})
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
			h.Write([]byte(fmt.Sprintf("%d %d %d\n", e.id, e.v, e.t.UnixNano())))
		}
		out = fmt.Sprintf("n=%d hash=%016x", len(ticks), h.Sum64())
	})
	fmt.Fprintln(w, out)
}

func main() {
	n := envInt("BG_TICKS", 100)
	sleep := time.Duration(envInt("BG_SLEEP_US", 1000)) * time.Microsecond
	go bg(1, n, sleep)
	go bg(2, n, sleep)
	http.HandleFunc("/", handle)
	http.ListenAndServe("127.0.0.1:"+os.Args[1], nil)
}
