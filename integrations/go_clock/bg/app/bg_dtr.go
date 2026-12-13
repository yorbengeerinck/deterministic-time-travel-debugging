//go:build dtr

package main

import "time"

func bindBg() { time.DtrBindBg(1) }
