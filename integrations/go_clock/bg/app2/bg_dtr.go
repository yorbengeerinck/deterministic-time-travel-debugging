//go:build dtr

package main

import "time"

func bindBg(id int) { time.DtrBindBg(id) }

func syncPoint(id int, fn func()) { time.DtrSync(id, fn) }
