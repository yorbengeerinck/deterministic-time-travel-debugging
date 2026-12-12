// Zelfde race als goracedemo/main.go, met een Date-header die bij de replay de opgenomen waarde krijgt.
// Gebruik: go_tsrv PORT
//
// Waarom: Go leest de klok via de vDSO en omzeilt libc, dus replay_clock.so werkt hier niet. net/http zet de
// Date-header uit time.Now(). Hier zetten we hem zelf, net als node_tag.js dat voor Node doet. Bij de replay
// wijst DTR_DATE_FILE naar het bestand dat replay.py bijhoudt: per clientpoort een int64 (little endian, offset
// 8*poort) met de opgenomen Date-seconde. Bij de opname (of zonder die variabele) is het de echte tijd.
//
// Labels: voor elke Redis-write stuurt de service via UDP "DTRTAG <uitgaand fd> <uitgaande poort> <inkomend fd>
// <clientpoort>", net als node_tag.js. Bij de opname gaat dat naar het discard-adres (de recorder ziet het), bij de
// replay naar DTR_TAG_ADDR. Zo weet de replay bij gelijke verzoeken welk antwoord bij welke client hoort.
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

var dateFile *os.File // nil bij de opname

var (
	tagSock net.PacketConn
	tagDest *net.UDPAddr
)

type connKey struct{}

// fdOf geeft het kernel-fd van een TCP-verbinding, of -1.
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

// label zegt welk inkomend verzoek (in, client) de volgende write op out doet. Een verloren label stopt niets.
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

// dial opent een Redis-verbinding en geeft de verbinding plus een commandofunctie terug.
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

// dateFor geeft de waarde van de Date-header voor een verzoek van remote (host:poort).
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

// Achtergrond-goroutine: klok en gedeelde lijst, elke stap als beurt (DtrSyncAuto).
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
	// THREADED=1: verzoeken overlappen en elk verzoek krijgt zijn eigen Redis-verbinding
	threaded := os.Getenv("THREADED") == "1"
	var shared func(...string) string
	var sharedConn net.Conn
	if !threaded {
		sharedConn, shared = dial()
	}
	var mu sync.Mutex // zonder THREADED: één verzoek tegelijk per service, de race zit tussen A en B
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
		body += " " + strconv.FormatInt(time.Now().UnixNano(), 10) // app-klok: via de klok-overlay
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
