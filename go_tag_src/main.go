// Same race as goracedemo/main.go, with DTRTAG labels (like node_tag.js) before every outgoing Redis write.
// Usage: go_tsrv_tag PORT
//
// Reason: with threads the replay cannot see without a label for which client request a Redis write happens. This label
// says that: DTRTAG <outgoing fd> <outgoing local port> 0 <client port>. During recording it goes to the
// discard address (port 9), during replay to DTR_TAG_ADDR. Date goes through the overlay (go_overlay).
package main

import (
	"bufio"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"
)

var tagConn net.Conn // nil if it fails; a lost label must never stop the service

func env(k, d string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return d
}

// dial opens a Redis connection and returns a command function and a close function. clientPort is the port
// of the request this connection is for ("" for the shared connection without threads).
func dial(clientPort string) (func(...string) string, func() error) {
	c, err := net.Dial("tcp", env("REDIS_HOST", "127.0.0.1")+":"+env("REDIS_PORT", "6379"))
	if err != nil {
		panic(err)
	}
	var fd int
	rc, _ := c.(*net.TCPConn).SyscallConn()
	rc.Control(func(f uintptr) { fd = int(f) })
	outPort := c.LocalAddr().(*net.TCPAddr).Port
	r := bufio.NewReader(c)
	return func(a ...string) string {
		if clientPort != "" && tagConn != nil {
			fmt.Fprintf(tagConn, "DTRTAG %d %d 0 %s\n", fd, outPort, clientPort)
		}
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
	}, c.Close
}

func main() {
	if tc, err := net.Dial("udp", env("DTR_TAG_ADDR", "127.0.0.1:9")); err == nil {
		tagConn = tc
		tc.Write([]byte("DTRHELLO\n")) // eerste datagram alvast, zoals node_tag.js
	}
	// THREADED=1: requests overlap and every request gets its own Redis connection
	threaded := os.Getenv("THREADED") == "1"
	var shared func(...string) string
	if !threaded {
		shared, _ = dial("")
	}
	var mu sync.Mutex // without THREADED: one request at a time per service, the race is between A and B
	fmt.Printf("PIDS service=%d\n", os.Getpid())
	err := http.ListenAndServe("0.0.0.0:"+os.Args[1], http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		cmd := shared
		if threaded {
			_, cp, _ := net.SplitHostPort(r.RemoteAddr)
			own, done := dial(cp)
			defer done()
			cmd = own
		} else {
			mu.Lock()
			defer mu.Unlock()
		}
		stock, _ := strconv.Atoi(cmd("GET", "stock"))
		body := "sold-out"
		if stock > 0 {
			time.Sleep(5 * time.Millisecond)
			cmd("SET", "stock", strconv.Itoa(stock-1))
			body = "ok"
		}
		w.Header().Set("Content-Length", strconv.Itoa(len(body)))
		io.WriteString(w, body)
	}))
	panic(err)
}
