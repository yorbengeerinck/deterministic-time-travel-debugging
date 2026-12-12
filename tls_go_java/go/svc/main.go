// Race-service in Go met TLS aan beide kanten: HTTPS naar de client en TLS naar Redis.
// Zelfde logica als race_redis_tls.js (niet-threaded: één gedeelde Redis-verbinding, verzoeken na elkaar).
// Gebruik: TLS_CERT=... TLS_KEY=... REDIS_CA=... [REDIS_PORT=6413] [DEP_PLAIN=1] [TAG=1] ./svc PORT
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
	mu sync.Mutex // zoals de wachtrij van race_redis_tls.js: één koop tegelijk
	rc net.Conn
	rd *bufio.Reader
)

// cmd stuurt één Redis-commando namens het verzoek van clientAddr (label voor de recorder, anders niets).
func cmd(clientAddr string, args ...string) string {
	s := fmt.Sprintf("*%d\r\n", len(args))
	for _, a := range args {
		s += fmt.Sprintf("$%d\r\n%s\r\n", len(a), a)
	}
	io.WriteString(rc, s)
	tag.Label(rc, clientAddr) // ná de write: het S-stuk gaat dan vooraf, zoals node_tag.js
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
	if os.Getenv("DEP_PLAIN") == "1" { // replay: de stub spreekt klare tekst
		rc = raw
	} else {
		pool := x509.NewCertPool()
		pem, err := os.ReadFile(os.Getenv("REDIS_CA"))
		if err != nil || !pool.AppendCertsFromPEM(pem) {
			panic("REDIS_CA niet te lezen")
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
			w.Header()["Date"] = nil // de Date-header is de klok; die reproduceren we niet (zie PUBLICATIE_PLAN)
			w.Write([]byte(body))
		}))
}
