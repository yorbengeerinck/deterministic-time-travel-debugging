// Package tag geeft de ontsleutelde TLS-inhoud van een Go-service aan de recorder, net als node_tag.js.
// DTRTLS <fd> markeert een TLS-verbinding (de handshake die eraan voorafgaat wordt weggegooid);
// DTRPLAIN R|S <fd> <lengte> gevolgd door de bytes geeft de klare tekst (R = ontvangen, S = verstuurd).
// Alleen actief bij de opname (TAG=1). Zonder TAG is alles een doorgeefluik, dus de replay gebruikt dit niet.
package tag

import (
	"crypto/tls"
	"fmt"
	"net"
	"os"
	"sync"
	"syscall"
)

const chunk = 7000 // de recorder bewaart hoogstens 8 KB per gebeurtenis

var (
	on   = os.Getenv("TAG") == "1"
	udp  net.PacketConn
	dest *net.UDPAddr
)

// Een ongeconnecteerde socket met WriteTo: bij een connected UDP-socket geeft een gesloten poort
// (ICMP) bij elke tweede send ECONNREFUSED, en dan verdwijnen de labels stilzwijgend.
func init() {
	if !on {
		return
	}
	addr := os.Getenv("DTR_TAG_ADDR")
	if addr == "" {
		addr = "127.0.0.1:9" // discard-poort: de recorder ziet het als gewoon verkeer
	}
	d, err1 := net.ResolveUDPAddr("udp", addr)
	c, err2 := net.ListenPacket("udp", "127.0.0.1:0")
	if err1 == nil && err2 == nil {
		dest, udp = d, c
		send([]byte("DTRHELLO\n")) // warm-up, zoals node_tag.js
	}
}

func send(b []byte) {
	if udp != nil {
		udp.WriteTo(b, dest) // een verloren datagram mag de service nooit doen stoppen
	}
}

func plain(dir string, fd int, b []byte) {
	for off := 0; off < len(b); off += chunk {
		part := b[off:min(off+chunk, len(b))]
		msg := append([]byte(fmt.Sprintf("DTRPLAIN %s %d %d\n", dir, fd, len(part))), part...)
		send(msg)
	}
}

// fdOf geeft het kernel-fd van de onderliggende TCP-socket.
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

type conn struct {
	net.Conn
	fd int
}

// inbound onthoudt per clientadres (ip:poort) het fd van de inkomende TLS-verbinding, voor de labels.
var (
	inMu    sync.Mutex
	inbound = map[string]int{}
)

// Wrap markeert een na de handshake voltooide tls.Conn en geeft de verpakte verbinding terug.
func wrap(tc *tls.Conn) net.Conn {
	if !on {
		return tc
	}
	fd := fdOf(tc.NetConn())
	inMu.Lock()
	inbound[tc.RemoteAddr().String()] = fd
	inMu.Unlock()
	send([]byte(fmt.Sprintf("DTRTLS %d\n", fd)))
	return &conn{tc, fd}
}

// Label zegt de recorder welk inkomend verzoek (clientAddr = r.RemoteAddr) de volgende write op out doet,
// zoals node_tag.js dat met AsyncLocalStorage doet: DTRTAG <uitgaand fd> <uitgaande lokale poort> <inkomend fd> <clientpoort>.
// Aanroepen vóór de write, met het verzoek dat de write veroorzaakt.
func Label(out net.Conn, clientAddr string) {
	c, ok := out.(*conn)
	if !on || !ok {
		return
	}
	inMu.Lock()
	inFd, found := inbound[clientAddr]
	inMu.Unlock()
	_, cp, err := net.SplitHostPort(clientAddr)
	if !found || err != nil {
		return
	}
	port := out.LocalAddr().(*net.TCPAddr).Port
	send([]byte(fmt.Sprintf("DTRTAG %d %d %d %s\n", c.fd, port, inFd, cp)))
}

func (c *conn) Read(b []byte) (int, error) {
	n, err := c.Conn.Read(b)
	if n > 0 {
		plain("R", c.fd, b[:n])
	}
	return n, err
}

func (c *conn) Write(b []byte) (int, error) {
	plain("S", c.fd, b) // vóór de SSL-write, zodat het S-stuk de versleutelde bytes voorafgaat
	return c.Conn.Write(b)
}

// Client maakt een TLS-client-verbinding op raw en geeft die verpakt terug.
func Client(raw net.Conn, cfg *tls.Config) (net.Conn, error) {
	tc := tls.Client(raw, cfg)
	if err := tc.Handshake(); err != nil {
		raw.Close()
		return nil, err
	}
	return wrap(tc), nil
}

// Listener is een net.Listener die elke verbinding met TLS afhandelt en verpakt.
type Listener struct {
	net.Listener
	Cfg *tls.Config
}

// Accept doet de handshake per verbinding; een mislukte handshake wordt overgeslagen.
func (l Listener) Accept() (net.Conn, error) {
	for {
		raw, err := l.Listener.Accept()
		if err != nil {
			return nil, err
		}
		tc := tls.Server(raw, l.Cfg)
		if err := tc.Handshake(); err != nil {
			raw.Close()
			continue
		}
		return wrap(tc), nil
	}
}
