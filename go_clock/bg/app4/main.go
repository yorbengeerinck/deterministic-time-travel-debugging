// Same race as goracedemo/main.go, with a Date header that gets the recorded value during replay.
// Usage: go_tsrv PORT
//
// Why: Go reads the clock through the vDSO and bypasses libc, so replay_clock.so does not work here. net/http sets the
// Date header from time.Now(). Here we set it ourselves, just like node_tag.js does for Node. During replay
// DTR_DATE_FILE points to the file that replay.py maintains: per client port an int64 (little endian, offset
// 8*port) with the recorded Date second. During recording (or without that variable) it is the real time.
//
// Labels: before every Redis write the service sends the UDP message "DTRTAG <outgoing fd> <outgoing port> <incoming fd>
// <client port>", just like node_tag.js. During recording it goes to the discard address (the recorder sees it), during
// replay to DTR_TAG_ADDR. That way the replay knows which answer belongs to which client when requests are identical.
package main

import (
	"bufio"
	"context"
	"encoding/binary"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

var dateFile *os.File // nil while recording

var (
	tagSock net.PacketConn
	tagDest *net.UDPAddr
)

type connKey struct{}

// fdOf returns the kernel fd of a TCP connection, or -1.
func fdOf(c net.Conn) int {
	sc, ok := c.(syscall.Conn)
	if !ok {
		return -1
	}
	raw, err := sc.SyscallConn()
	if err != nil {
		return -1
	}
	fd := -1
	raw.Control(func(f uintptr) { fd = int(f) })
	return fd
}

// label says which incoming request (in, client) the next write on out is for. A lost label stops nothing.
func label(out, in net.Conn, client string) {
	_, cp, err := net.SplitHostPort(client)
	if tagSock == nil || in == nil || err != nil {
		return
	}
	msg := fmt.Sprintf("DTRTAG %d %d %d %s\n", fdOf(out), out.LocalAddr().(*net.TCPAddr).Port, fdOf(in), cp)
	tagSock.WriteTo([]byte(msg), tagDest)
}

func env(k, d string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return d
}

// dial opens a Redis connection and returns the connection and a command function.
func dial() (net.Conn, func(...string) string) {
	c, err := net.Dial("tcp", env("REDIS_HOST", "127.0.0.1")+":"+env("REDIS_PORT", "6379"))
	if err != nil {
		panic(err)
	}
	r := bufio.NewReader(c)
	return c, func(a ...string) string {
		s := fmt.Sprintf("*%d\r\n", len(a))
		for _, x := range a {
			s += fmt.Sprintf("$%d\r\n%s\r\n", len(x), x)
		}
		io.WriteString(c, s)
		line, err := r.ReadString('\n')
		if err != nil {
			panic(err)
		}
		if strings.HasPrefix(line, "$") && !strings.HasPrefix(line, "$-1") {
			v, _ := r.ReadString('\n')
			return strings.TrimSpace(v)
		}
		return ""
	}
}

// dateFor returns the value of the Date header for a request from remote (host:port).
func dateFor(remote string) string {
	now := time.Now()
	if dateFile != nil {
		_, ps, err := net.SplitHostPort(remote)
		port, err2 := strconv.Atoi(ps)
		var b [8]byte
		if err == nil && err2 == nil {
			if _, err := dateFile.ReadAt(b[:], int64(8*port)); err == nil {
				if sec := int64(binary.LittleEndian.Uint64(b[:])); sec > 0 {
					now = time.Unix(sec, 0)
				}
			}
		}
	}
	return now.UTC().Format(http.TimeFormat)
}

var (
	bgMu    sync.Mutex
	bgTicks []string
)

// Background goroutine: clock and shared list, every step as a turn (DtrSyncAuto).
func bgRun(id, n int) {
	time.DtrBindBg(id)
	for i := 0; i < n; i++ {
		time.DtrSyncAuto(func() {
			t := time.Now()
			bgMu.Lock()
			bgTicks = append(bgTicks, fmt.Sprintf("%d:%d", id, t.UnixNano()))
			bgMu.Unlock()
		})
		time.Sleep(time.Millisecond)
	}
}

func main() {
	go bgRun(1, 200)
	go bgRun(2, 200)
	if p := os.Getenv("DTR_DATE_FILE"); p != "" {
		f, err := os.Open(p)
		if err != nil {
			panic(err)
		}
		dateFile = f
	}
	if d, err := net.ResolveUDPAddr("udp", env("DTR_TAG_ADDR", "127.0.0.1:9")); err == nil {
		if c, err := net.ListenPacket("udp", "127.0.0.1:0"); err == nil {
			tagSock, tagDest = c, d
			tagSock.WriteTo([]byte("DTRHELLO\n"), tagDest) // warm-up, zoals node_tag.js
		}
	}
	// THREADED=1: requests overlap and every request gets its own Redis connection
	threaded := os.Getenv("THREADED") == "1"
	var shared func(...string) string
	var sharedConn net.Conn
	if !threaded {
		sharedConn, shared = dial()
	}
	var mu sync.Mutex // without THREADED: one request at a time per service, the race is between A and B
	fmt.Printf("PIDS service=%d\n", os.Getpid())
	srv := &http.Server{Addr: "0.0.0.0:" + os.Args[1],
		ConnContext: func(ctx context.Context, c net.Conn) context.Context { return context.WithValue(ctx, connKey{}, c) }}
	srv.Handler = http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		out, send := sharedConn, shared
		if threaded {
			out, send = dial()
			defer out.Close()
		} else {
			mu.Lock()
			defer mu.Unlock()
		}
		in, _ := r.Context().Value(connKey{}).(net.Conn)
		cmd := func(a ...string) string { label(out, in, r.RemoteAddr); return send(a...) }
		stock, _ := strconv.Atoi(cmd("GET", "stock"))
		body := "sold-out"
		if stock > 0 {
			time.Sleep(5 * time.Millisecond)
			cmd("SET", "stock", strconv.Itoa(stock-1))
			body = "ok"
		}
		body += " " + strconv.FormatInt(time.Now().UnixNano(), 10) // app clock: through the clock overlay
		var bg string
		time.DtrSyncAuto(func() {
			bgMu.Lock()
			defer bgMu.Unlock()
			last := ""
			if len(bgTicks) > 0 {
				last = bgTicks[len(bgTicks)-1]
			}
			bg = fmt.Sprintf("bg n=%d last=%s", len(bgTicks), last)
		})
		body += " " + bg
		w.Header().Set("Date", dateFor(r.RemoteAddr))
		w.Header().Set("Content-Length", strconv.Itoa(len(body)))
		io.WriteString(w, body)
	})
	panic(srv.ListenAndServe())
}
