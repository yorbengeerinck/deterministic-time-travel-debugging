package runtime

// DtrGoid returns the id of the current goroutine. For the clock overlay in package time (dtr_clock.go): much cheaper than
// reading the id from runtime.Stack. Only through go build -overlay.
func DtrGoid() int64 {
	return int64(getg().goid)
}
