// Microbenchmark: cost of time.Now() per call, with and without the clock overlay.
// BENCH_N calls in one goroutine; BENCH_BIND=1 binds the goroutine as background goroutine (dtr build only).
package main

import (
	"fmt"
	"os"
	"strconv"
	"time"
)

func main() {
	n, _ := strconv.Atoi(os.Getenv("BENCH_N"))
	done := make(chan time.Duration)
	go func() {
		bindBg(1)
		var sink int64
		start := time.Now()
		for i := 0; i < n; i++ {
			sec, _, _ := time.Now().Date()
			sink += int64(sec)
		}
		done <- time.Since(start)
		_ = sink
	}()
	d := <-done
	fmt.Printf("%d aanroepen: %.1f ns per aanroep\n", n, float64(d.Nanoseconds())/float64(n))
}
