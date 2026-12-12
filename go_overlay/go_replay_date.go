package http

import (
	"encoding/binary"
	"net"
	"os"
	"strconv"
	"time"
)

// Overlay (go_overlay): de Date-header van net/http. Zonder DTR_DATE_FILE de echte tijd; bij de replay de opgenomen
// seconde voor de clientpoort (int64 little endian op offset 8*poort), zoals node_tag.js voor Node doet.
var goReplayFile = openGoReplayFile()

func openGoReplayFile() *os.File {
	p := os.Getenv("DTR_DATE_FILE")
	if p == "" {
		return nil
	}
	f, err := os.Open(p)
	if err != nil {
		panic(err)
	}
	return f
}

func goReplayDate(remote string) time.Time {
	now := time.Now()
	if goReplayFile == nil {
		return now
	}
	_, ps, err := net.SplitHostPort(remote)
	port, err2 := strconv.Atoi(ps)
	if err != nil || err2 != nil {
		return now
	}
	var b [8]byte
	if _, err := goReplayFile.ReadAt(b[:], int64(8*port)); err != nil {
		return now
	}
	if sec := int64(binary.LittleEndian.Uint64(b[:])); sec > 0 {
		return time.Unix(sec, 0)
	}
	return now
}
