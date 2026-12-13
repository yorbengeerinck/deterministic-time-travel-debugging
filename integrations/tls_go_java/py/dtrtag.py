"""Decrypted content of asyncio TLS to the recorder, like node_tag.js and go/tag/tag.go.

Asyncio speaks TLS through ssl.SSLObject (memory BIO), so libssl uprobes do not see the fd. This module hooks into
SSLProtocol (which socket) and SSLObject.read/write (the plaintext) and sends:
  DTRTLS <fd>                              after the handshake (the handshake bytes are thrown away)
  DTRPLAIN R|S <fd> <length>\\n<bytes>      plaintext, received (R) or sent (S)
  DTRTAG <out fd> <out port> <in fd> <client port>
                                           an outgoing write belongs to the incoming request of the current task

Only active with TAG=1 (recording). Without TAG it does nothing, so the replay does not use it.
The service calls tag_request(writer) in the handler of every incoming request; that makes the labels per task
(asyncio tasks inherit their context), so concurrent requests do not get mixed up.
"""
import contextvars
import os
import socket
import ssl

import asyncio.sslproto as sp

ON = os.environ.get("TAG") == "1"
CLIENT = contextvars.ContextVar("dtr_client", default=None)  # (incoming fd, client port) of this task
CHUNK = 7000  # the recorder keeps at most 8 KB per event

_udp = None
_dst = None
if ON:
    _host, _port = (os.environ.get("DTR_TAG_ADDR") or "127.0.0.1:9").split(":")
    _dst = (_host, int(_port))
    _udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)  # unconnected: no ECONNREFUSED after ICMP
    _udp.sendto(b"DTRHELLO\n", _dst)


def _send(msg):
    try:
        _udp.sendto(msg, _dst)
    except OSError:
        pass  # a lost label must never stop the service


def _plain(direction, fd, data):
    for off in range(0, len(data), CHUNK):
        part = data[off:off + CHUNK]
        _send(b"DTRPLAIN %s %d %d\n" % (direction, fd, len(part)) + part)


def tag_request(writer):
    """Call in the handler of an incoming request, before the first Redis command."""
    if ON:
        sock = writer.get_extra_info("socket")
        CLIENT.set((sock.fileno(), writer.get_extra_info("peername")[1]))


if ON:
    _orig_handshake = sp.SSLProtocol._on_handshake_complete

    def _on_handshake_complete(self, exc):
        # Before the original: it already reads the first app data (the request can come with the Finished).
        if exc is None and self._transport is not None and self._sslobj is not None:
            sock = self._transport.get_extra_info("socket")
            fd = sock.fileno()
            # (fd, local port, is outgoing): only outgoing writes get a DTRTAG
            self._sslobj._dtr = (fd, sock.getsockname()[1], not self._server_side)
            _send(b"DTRTLS %d\n" % fd)
        _orig_handshake(self, exc)

    sp.SSLProtocol._on_handshake_complete = _on_handshake_complete

    _orig_write = ssl.SSLObject.write

    def _write(self, data, *args):
        d = getattr(self, "_dtr", None)
        if d:
            _plain(b"S", d[0], bytes(data))  # first the plaintext, then the label (like node_tag.js)
            client = CLIENT.get()
            if d[2] and client is not None:
                _send(b"DTRTAG %d %d %d %d\n" % (d[0], d[1], client[0], client[1]))
        return _orig_write(self, data, *args)

    ssl.SSLObject.write = _write

    _orig_read = ssl.SSLObject.read

    def _read(self, length=1024, buffer=None):
        res = _orig_read(self, length, buffer)
        d = getattr(self, "_dtr", None)
        if d and res:
            _plain(b"R", d[0], bytes(buffer[:res]) if buffer is not None else res)
        return res

    ssl.SSLObject.read = _read
