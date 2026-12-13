// Package tag gives the decrypted TLS content of a Go service to the recorder, just like node_tag.js.
// DTRTLS <fd> marks a TLS connection (the handshake before it is thrown away);
// DTRPLAIN R|S <fd> <length> followed by the bytes gives the plaintext (R = received, S = sent).
// Only active while recording (TAG=1). Without TAG everything is a pass-through, so the replay does not use this.
package tag

import (
	"crypto/tls"
	"fmt"
	"net"
	"os"
	"sync"
	"syscall"
)

const chunk = 7000 // the recorder keeps at most 8 KB per event

var (
	on   = os.Getenv("TAG") == "1"
	udp  net.PacketConn
	dest *net.UDPAddr
)

// An unconnected socket with WriteTo: with a connected UDP socket a closed port
// (ICMP) gives ECONNREFUSED on every second send, and then the labels silently disappear.
func init() {
	if !on {
		return
	}
	addr := os.Getenv("DTR_TAG_ADDR")
	if addr == "" {
		addr = "127.0.0.1:9" // discard port: the recorder sees it as ordinary traffic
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
		udp.WriteTo(b, dest) // a lost datagram must never stop the service
	}
}

func plain(dir string, fd int, b []byte) {
	for off := 0; off < len(b); off += chunk {
		part := b[off:min(off+chunk, len(b))]
		msg := append([]byte(fmt.Sprintf("DTRPLAIN %s %d %d\n", dir, fd, len(part))), part...)
		send(msg)
	}
}

// fdOf returns the kernel fd of the underlying TCP socket.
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

// inbound remembers per client address (ip:port) the fd of the incoming TLS connection, for the labels.
var (
	inMu    sync.Mutex
	inbound = map[string]int{}
)

// Wrap marks a tls.Conn after the handshake and returns the wrapped connection.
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

// Label tells the recorder which incoming request (clientAddr = r.RemoteAddr) the next write on out is for,
// as node_tag.js does with AsyncLocalStorage: DTRTAG <outgoing fd> <outgoing local port> <incoming fd> <client port>.
// Call it before the write, with the request that causes the write.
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
	plain("S", c.fd, b) // before the SSL write, so that the S chunk precedes the encrypted bytes
	return c.Conn.Write(b)
}

// Client makes a TLS client connection on raw and returns it wrapped.
func Client(raw net.Conn, cfg *tls.Config) (net.Conn, error) {
	tc := tls.Client(raw, cfg)
	if err := tc.Handshake(); err != nil {
		raw.Close()
		return nil, err
	}
	return wrap(tc), nil
}

// Listener is a net.Listener that handles TLS for every connection and wraps it.
type Listener struct {
	net.Listener
	Cfg *tls.Config
}

// Accept does the handshake per connection; a failed handshake is skipped.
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
