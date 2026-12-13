//go:build dtr

package main

import (
	"os"
	"time"
)

func bindBg(id int) {
	if os.Getenv("BENCH_BIND") == "1" {
		time.DtrBindBg(id)
	}
}
