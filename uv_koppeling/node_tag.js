// Node preload for the replay: says for which incoming HTTP request every outgoing write happens.
// An event loop serves all requests in one thread; from the recording alone this cannot be derived.
//
// Usage: node --require ./node_tag.js service.js
//
// Every 'request' of an http(s) server runs in an AsyncLocalStorage context with the client socket; promises,
// timers and socket callbacks started by the handler inherit it. When the service writes to another socket (e.g.
// Redis) inside such a context, the preload first sends a UDP label:
//   DTRTAG <outgoing fd> <outgoing local port> <incoming fd> <port of the client>
// While recording it goes to the discard address (port 9): the recorder sees it as ordinary traffic and
// sessions_of reads it. During replay it goes to DTR_TAG_ADDR=host:port, where the replay uses it live.
//
// shortcut: only http and https servers; a raw net server or a TLS client to the dependency is not
// labelled. Extend when such a service shows up.
"use strict";
const { AsyncLocalStorage } = require("async_hooks");
const dgram = require("dgram");
const http = require("http");
const https = require("https");
const net = require("net");
const tls = require("tls");

const als = new AsyncLocalStorage();
const [tagHost, tagPort] = (process.env.DTR_TAG_ADDR || "127.0.0.1:9").split(":");
const tagSock = dgram.createSocket("udp4");
tagSock.on("error", () => {}); // a lost label must never stop the service
tagSock.unref();
// Send a first datagram right away: the very first send of a not yet bound socket is otherwise not recorded.
tagSock.send(Buffer.from("DTRHELLO\n"), Number(tagPort), tagHost);

function fdOf(sock) {
  return sock._handle && typeof sock._handle.fd === "number" ? sock._handle.fd : -1;
}

function label(out, inbound) {
  const outFd = fdOf(out), inFd = fdOf(inbound);
  if (outFd < 0 || inFd < 0)
    return;
  const msg = Buffer.from(`DTRTAG ${outFd} ${out.localPort || 0} ${inFd} ${inbound.remotePort || 0}\n`);
  tagSock.send(msg, Number(tagPort), tagHost);
}

// TLS on the server side. Node normally reads HTTP input through the native parser, which reads the TLS handle directly
// and never gives the decrypted data as a 'data' event. We set _consumed before the listeners run: then the data goes
// through 'data', where we watch. The recorder only sees encrypted bytes, so the decrypted content goes over UDP
// (DTRPLAIN) to the same receiver as the labels; sessions_of uses it instead of the kernel bytes.
const PLAIN_CHUNK = 7000; // the recorder keeps at most 8 KB per event
function plainSend(sock, dir, data) {
  if (process.env.DTR_NOPLAIN) // not needed during replay, and too much UDP for the receiver
    return;
  const fd = fdOf(sock);
  if (fd < 0)
    return;
  for (let off = 0; off < data.length; off += PLAIN_CHUNK) {
    const part = data.subarray(off, off + PLAIN_CHUNK);
    const head = Buffer.from(`DTRPLAIN ${dir} ${fd} ${part.length}
`);
    tagSock.send(Buffer.concat([head, part]), Number(tagPort), tagHost);
  }
}
function tlsTap(sock) {
  if (sock._dtrPlain || !sock._handle)
    return;
  sock._dtrPlain = true;
  sock._handle._consumed = true; // http then reads through 'data' instead of the native parser
}
// Outgoing TLS connections (e.g. to Redis with TLS): the client speaks TLS itself, so the plaintext is available here.
const tlsConnect = tls.connect;
tls.connect = function (...args) {
  const sock = tlsConnect.apply(this, args);
  sock._dtrPlain = true; // writes and received data are recorded as DTRPLAIN
  return sock;
};

const socketEmit = net.Socket.prototype.emit;
net.Socket.prototype.emit = function (event, ...args) {
  if (event === "data" && this._dtrPlain && args[0] && args[0].length !== undefined)
    plainSend(this, "R", Buffer.from(args[0]));
  return socketEmit.call(this, event, ...args);
};

for (const Server of [http.Server, https.Server]) {
  const emit = Server.prototype.emit;
  Server.prototype.emit = function (event, req, ...rest) {
    if (event === "secureConnection" && req instanceof tls.TLSSocket)
      tlsTap(req);
    if (event === "request" && req && req.socket)
      return als.run(req.socket, () => emit.call(this, event, req, ...rest));
    return emit.call(this, event, req, ...rest);
  };
}

// In Node the Date header comes from a cache refreshed on a timer, not from the clock of the answer. Set it ourselves
// at the moment the headers leave, from the clock the request sees at that moment (during replay the recorded time).
// During replay (DTR_DATE_FILE) the recorded Date second per client port is in that file; then the header is exactly
// the recorded one. During recording (or without that variable) it is the real time.
const fs = require("fs");
const dateFd = process.env.DTR_DATE_FILE ? fs.openSync(process.env.DTR_DATE_FILE, "r") : -1;
function replayedDate(sock) {
  if (dateFd < 0 || !sock || !sock.remotePort)
    return null;
  const b = Buffer.alloc(8);
  fs.readSync(dateFd, b, 0, 8, 8 * sock.remotePort);
  const sec = Number(b.readBigInt64LE(0));
  return sec > 0 ? sec * 1000 : null;
}
const writeHead = http.ServerResponse.prototype.writeHead;
http.ServerResponse.prototype.writeHead = function (...args) {
  if (!this.hasHeader("Date")) {
    const ms = replayedDate(this.socket);
    this.setHeader("Date", new Date(ms !== null ? ms : Date.now()).toUTCString());
  }
  return writeHead.apply(this, args);
};

const write = net.Socket.prototype.write;
net.Socket.prototype.write = function (...args) {
  if (this._dtrPlain && args[0] != null) {
    const data = Buffer.isBuffer(args[0]) ? args[0] : Buffer.from(String(args[0]), typeof args[1] === "string" ? args[1] : "utf8");
    if (fdOf(this) >= 0)
      plainSend(this, "S", data);
    else // not connected yet (outgoing TLS): record as soon as the connection is there, before the data
      this.once("connect", () => plainSend(this, "S", data)); // fd only exists after the TCP connect, before SSL_write
  }
  const inbound = als.getStore();
  if (inbound && inbound !== this) {
    if (this.localPort) {
      label(this, inbound);
    } else {
      // still connecting: delay the write until after the label, so that the label always precedes the data
      this.once("connect", () => { label(this, inbound); write.apply(this, args); });
      return true;
    }
  }
  return write.apply(this, args);
};
