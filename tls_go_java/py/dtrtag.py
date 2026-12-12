"""Ontsleutelde inhoud van asyncio-TLS naar de recorder, net als node_tag.js en go/tag/tag.go.

Asyncio praat TLS via ssl.SSLObject (memory-BIO), dus libssl-uprobes zien de fd niet. Deze module
haakt zich in SSLProtocol (welke socket) en SSLObject.read/write (de klare tekst) en stuurt:
  DTRTLS <fd>                              na de handshake (de handshake-bytes worden weggegooid)
  DTRPLAIN R|S <fd> <lengte>\\n<bytes>      klare tekst, ontvangen (R) of verstuurd (S)
  DTRTAG <uit fd> <uit poort> <in fd> <clientpoort>
                                            uitgaande write hoort bij het inkomende verzoek van de huidige task

Alleen actief met TAG=1 (de opname). Zonder TAG doet alles niets, dus de replay gebruikt dit niet.
De service roept tag_request(writer) aan in de handler van elk inkomend verzoek; dat maakt de labels
per task (asyncio-taken erven hun context), zodat gelijktijdige verzoeken niet door elkaar lopen.
"""
import contextvars
import os
import socket
import ssl

import asyncio.sslproto as sp

ON = os.environ.get("TAG") == "1"
CLIENT = contextvars.ContextVar("dtr_client", default=None)  # (inkomend fd, clientpoort) van deze task
CHUNK = 7000  # de recorder bewaart hoogstens 8 KB per gebeurtenis

_udp = None
_dst = None
if ON:
    _host, _port = (os.environ.get("DTR_TAG_ADDR") or "127.0.0.1:9").split(":")
    _dst = (_host, int(_port))
    _udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)  # ongeconnecteerd: geen ECONNREFUSED na ICMP
    _udp.sendto(b"DTRHELLO\n", _dst)


def _send(msg):
    try:
        _udp.sendto(msg, _dst)
    except OSError:
        pass  # een verloren label mag de service nooit doen stoppen


def _plain(direction, fd, data):
    for off in range(0, len(data), CHUNK):
        part = data[off:off + CHUNK]
        _send(b"DTRPLAIN %s %d %d\n" % (direction, fd, len(part)) + part)


def tag_request(writer):
    """Aanroepen in de handler van een inkomend verzoek, vóór het eerste Redis-commando."""
    if ON:
        sock = writer.get_extra_info("socket")
        CLIENT.set((sock.fileno(), writer.get_extra_info("peername")[1]))


if ON:
    _orig_handshake = sp.SSLProtocol._on_handshake_complete

    def _on_handshake_complete(self, exc):
        # Vóór het origineel: die leest de eerste app-data al (de request kan met de Finished meekomen).
        if exc is None and self._transport is not None and self._sslobj is not None:
            sock = self._transport.get_extra_info("socket")
            fd = sock.fileno()
            # (fd, lokale poort, is uitgaand): alleen uitgaande schrijfacties krijgen een DTRTAG
            self._sslobj._dtr = (fd, sock.getsockname()[1], not self._server_side)
            _send(b"DTRTLS %d\n" % fd)
        _orig_handshake(self, exc)

    sp.SSLProtocol._on_handshake_complete = _on_handshake_complete

    _orig_write = ssl.SSLObject.write

    def _write(self, data, *args):
        d = getattr(self, "_dtr", None)
        if d:
            _plain(b"S", d[0], bytes(data))  # eerst de klare tekst, dan het label (zoals node_tag.js)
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
