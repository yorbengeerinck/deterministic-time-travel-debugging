// Proof of concept: a background goroutine with time.Now(), the values end up in the body of the HTTP response.
//
// Recording:  BG_MODE=rec BG_SCHED_FILE=rec/sched.txt DTR_BG_DIR=rec DTR_BG_MODE=rec ./app PORT
// Replay:  BG_MODE=replay BG_SCHED_FILE=rec/sched.txt DTR_BG_DIR=rec ./app PORT
//
// Coupling with the scheduler: the handler records how many ticks the background goroutine had done (s) at the
// moment of reading. During replay the handler waits until those s ticks exist and reads exactly tick s-1. The tick
// values come from the bg clock stream (dtr_bg.go). That way the answer does not depend on how goroutines run.
package main

import (
	"fmt"
	"net/http"
	"os"
	"strconv"
	"sync"
	"time"
)

var (
	mu       sync.Mutex
	ticks    []time.Time // tick k = k-th time.Now() of the background goroutine
	replay   bool
	schedF   string
	schedLog []int // replay: s per request, in order
	reqN     int
)

func envInt(name string, def int) int {
	if v, err := strconv.Atoi(os.Getenv(name)); err == nil {
		return v
	}
	return def
}

func bg(n int, sleep time.Duration) {
	bindBg()
	for i := 0; i < n; i++ {
		t := time.Now()
		mu.Lock()
		ticks = append(ticks, t)
		mu.Unlock()
		time.Sleep(sleep)
	}
}

func handle(w http.ResponseWriter, r *http.Request) {
	mu.Lock()
	k := reqN
	reqN++
	var s int
	if replay {
		if k >= len(schedLog) {
			mu.Unlock()
			http.Error(w, "no scheduler log for this request", 500)
			return
		}
		s = schedLog[k]
		if os.Getenv("BG_NOSCHED") == "1" { // negative control: read the tick of this moment, ignore the recording
			s = len(ticks)
		}
		mu.Unlock()
		for { // wait until the background has reached the recorded tick
			mu.Lock()
			n := len(ticks)
			mu.Unlock()
			if n >= s {
				break
			}
			time.Sleep(50 * time.Microsecond)
		}
		mu.Lock()
	} else {
		s = len(ticks)
		if f, err := os.OpenFile(schedF, os.O_APPEND|os.O_CREATE|os.O_WRONLY, 0644); err == nil {
			fmt.Fprintln(f, s)
			f.Close()
		}
	}
	var t time.Time
	if s > 0 {
		t = ticks[s-1]
	}
	mu.Unlock()
	fmt.Fprintf(w, "verzoek=%d tikken=%d bg_unix_nano=%d\n", k, s, t.UnixNano())
}

func main() {
	schedF = os.Getenv("BG_SCHED_FILE")
	replay = os.Getenv("BG_MODE") == "replay"
	if replay {
		if raw, err := os.ReadFile(schedF); err == nil {
			for _, line := range splitLines(string(raw)) {
				v, _ := strconv.Atoi(line)
				schedLog = append(schedLog, v)
			}
		}
	} else {
		os.WriteFile(schedF, nil, 0644)
	}
	n := envInt("BG_TICKS", 200)
	sleep := time.Duration(envInt("BG_SLEEP_US", 1000)) * time.Microsecond
	go bg(n, sleep)
	http.HandleFunc("/", handle)
	http.ListenAndServe("127.0.0.1:"+os.Args[1], nil)
}

func splitLines(s string) []string {
	var out []string
	start := 0
	for i := 0; i < len(s); i++ {
		if s[i] == '\n' {
			if i > start {
				out = append(out, s[start:i])
			}
			start = i + 1
		}
	}
	return out
}
