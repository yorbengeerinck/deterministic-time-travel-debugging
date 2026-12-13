// Race service in Go with TLS on both sides: HTTPS to the client and TLS to Redis.
// Same logic as race_redis_tls.js (not threaded: one shared Redis connection, requests one after another).
// Usage: TLS_CERT=... TLS_KEY=... REDIS_CA=... [REDIS_PORT=6413] [DEP_PLAIN=1] [TAG=1] ./svc PORT
package main

import (
	"bufio"
	"crypto/tls"
	"crypto/x509"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"strconv"
	"sync"
	"time"

	"tlsgo/tag"
)

func env(k, d string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return d
}

var (
	mu sync.Mutex // like the queue of race_redis_tls.js: one purchase at a time
	rc net.Conn
	rd *bufio.Reader
)

// cmd sends one Redis command on behalf of the request of clientAddr (label for the recorder, otherwise nothing).
func cmd(clientAddr string, args ...string) string {
	s := fmt.Sprintf("*%d\r\n", len(args))
	for _, a := range args {
		s += fmt.Sprintf("$%d\r\n%s\r\n", len(a), a)
	}
	io.WriteString(rc, s)
	tag.Label(rc, clientAddr) // after the write: the S chunk then comes first, like node_tag.js
	line, err := rd.ReadString('\n')
	if err != nil {
		panic(err)
	}
	if line[0] != '$' {
		return line[1 : len(line)-2]
	}
	n, _ := strconv.Atoi(line[1 : len(line)-2])
	if n < 0 {
		return ""
	}
	buf := make([]byte, n+2)
	io.ReadFull(rd, buf)
	return string(buf[:n])
}

func buy(clientAddr string) string {
	stock, _ := strconv.Atoi(cmd(clientAddr, "GET", "stock"))
	if stock <= 0 {
		return "sold-out"
	}
	time.Sleep(5 * time.Millisecond)
	cmd(clientAddr, "SET", "stock", strconv.Itoa(stock-1))
	return "ok"
}

func main() {
	cert, err := tls.LoadX509KeyPair(os.Getenv("TLS_CERT"), os.Getenv("TLS_KEY"))
	if err != nil {
		panic(err)
	}
	ln, err := net.Listen("tcp", "0.0.0.0:"+os.Args[1])
	if err != nil {
		panic(err)
	}

	raw, err := net.Dial("tcp", env("REDIS_HOST", "127.0.0.1")+":"+env("REDIS_PORT", "6413"))
	if err != nil {
		panic(err)
	}
	if os.Getenv("DEP_PLAIN") == "1" { // replay: the stub speaks plaintext
		rc = raw
	} else {
		pool := x509.NewCertPool()
		pem, err := os.ReadFile(os.Getenv("REDIS_CA"))
		if err != nil || !pool.AppendCertsFromPEM(pem) {
			panic("cannot read REDIS_CA")
		}
		rc, err = tag.Client(raw, &tls.Config{RootCAs: pool, ServerName: "localhost"})
		if err != nil {
			panic(err)
		}
	}
	rd = bufio.NewReader(rc)

	fmt.Printf("PIDS service=%d\n", os.Getpid())
	http.Serve(tag.Listener{Listener: ln, Cfg: &tls.Config{Certificates: []tls.Certificate{cert}}},
		http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			mu.Lock()
			body := buy(r.RemoteAddr)
			mu.Unlock()
			w.Header()["Date"] = nil // the Date header is the clock; we do not reproduce it (see docs/development-log.md)
			w.Write([]byte(body))
		}))
}
