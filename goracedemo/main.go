// Same race as race_app.py, in Go without libraries (raw RESP). Usage: tsrv PORT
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

func env(k, d string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return d
}

// dial opens a Redis connection and returns a command function and a close function.
func dial() (func(...string) string, func() error) {
	c, err := net.Dial("tcp", env("REDIS_HOST", "127.0.0.1")+":"+env("REDIS_PORT", "6379"))
	if err != nil {
		panic(err)
	}
	r := bufio.NewReader(c)
	return func(a ...string) string {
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
	// THREADED=1: requests overlap and every request gets its own Redis connection
	threaded := os.Getenv("THREADED") == "1"
	var shared func(...string) string
	if !threaded {
		shared, _ = dial()
	}
	var mu sync.Mutex // without THREADED: one request at a time per service, the race is between A and B
	fmt.Printf("PIDS service=%d\n", os.Getpid())
	err := http.ListenAndServe("0.0.0.0:"+os.Args[1], http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		cmd := shared
		if threaded {
			own, done := dial()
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
