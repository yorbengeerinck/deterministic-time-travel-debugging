package runtime

// DtrGoid geeft het id van de huidige goroutine. Voor de klok-overlay in package time (dtr_clock.go): veel goedkoper dan
// het id uit runtime.Stack te lezen. Alleen via go build -overlay.
func DtrGoid() int64 {
	return int64(getg().goid)
}
