// Zelfde race als goracedemo/main.go, met DTRTAG-labels (zoals node_tag.js) vóór elke uitgaande Redis-write.
// Gebruik: go_tsrv_tag PORT
//
// Reden: bij threads kan de replay zonder label niet zien voor welk clientverzoek een Redis-write gebeurt. Dit label
// vertelt dat: DTRTAG <uitgaande fd> <uitgaande lokale poort> 0 <clientpoort>. Bij de opname gaat het naar het
// discard-adres (poort 9), bij de replay naar DTR_TAG_ADDR. Date loopt via de overlay (go_overlay).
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

var tagConn net.Conn // nil als het niet lukt; een verloren label mag de service nooit stoppen

func env(k, d string) string {
	if v := os.Getenv(k); v != "" {
		return v
	}
	return d
}

// dial opent een Redis-verbinding en geeft een commandofunctie plus een sluitfunctie terug. clientPort is de poort
// van het verzoek waarvoor deze verbinding is ("" bij de gedeelde verbinding zonder threads).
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
	// THREADED=1: verzoeken overlappen en elk verzoek krijgt zijn eigen Redis-verbinding
	threaded := os.Getenv("THREADED") == "1"
	var shared func(...string) string
	if !threaded {
		shared, _ = dial("")
	}
	var mu sync.Mutex // zonder THREADED: één verzoek tegelijk per service, de race zit tussen A en B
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
