// Node-preload voor de replay: vertelt voor welk inkomend HTTP-verzoek elke uitgaande write gebeurt.
// Een event loop bedient alle verzoeken in één thread; uit de opname alleen is dat niet af te leiden.
//
// Gebruik: node --require ./node_tag.js service.js
//
// Elk 'request' van een http(s)-server loopt in een AsyncLocalStorage-context met de clientsocket; promises,
// timers en socket-callbacks die de handler start, erven die. Schrijft de service binnen zo'n context naar een
// andere socket (bv. Redis), dan stuurt de preload eerst een UDP-label:
//   DTRTAG <uitgaande fd> <uitgaande lokale poort> <inkomende fd> <poort van de client>
// Bij de opname gaat het naar het discard-adres (poort 9): de recorder ziet het als gewoon verkeer en
// sessions_of leest het. Bij de replay gaat het naar DTR_TAG_ADDR=host:poort, waar de replay het live gebruikt.
//
// shortcut: alleen http- en https-servers; een rauwe net-server of een TLS-client naar de afhankelijkheid wordt
// niet gelabeld. Uitbreiden als zo'n service opduikt.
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
tagSock.on("error", () => {}); // een verloren label mag de service nooit doen stoppen
tagSock.unref();
// Eerste datagram alvast verzenden: het allereerste verzenden van een nog niet gebonden socket wordt anders niet opgenomen.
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

// TLS aan de serverkant. Node leest HTTP-invoer normaal via de native parser, die dan de TLS-handle rechtstreeks leest
// en de ontsleutelde data nooit als 'data'-event geeft. We zetten _consumed vóór de listeners draaien: dan gaat de data
// via 'data', waar we meekijken. De recorder ziet alleen versleutelde bytes, dus de ontsleutelde inhoud gaat via UDP
// (DTRPLAIN) naar dezelfde ontvanger als de labels; sessions_of gebruikt die in plaats van de kernelbytes.
const PLAIN_CHUNK = 7000; // de recorder bewaart hoogstens 8 KB per gebeurtenis
function plainSend(sock, dir, data) {
  if (process.env.DTR_NOPLAIN) // bij de replay niet nodig, en te veel UDP voor de ontvanger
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
  sock._handle._consumed = true; // http leest dan via 'data' in plaats van de native parser
}
// Uitgaande TLS-verbindingen (bv. naar Redis met TLS): de client praat zelf TLS, dus de plaintext is hier beschikbaar.
const tlsConnect = tls.connect;
tls.connect = function (...args) {
  const sock = tlsConnect.apply(this, args);
  sock._dtrPlain = true; // schrijfacties en ontvangen data worden als DTRPLAIN opgenomen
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

// De Date-header komt in Node van een cache die op een timer ververst, niet van de klok van het antwoord. Zet hem zelf
// op het moment dat de headers weggaan, uit de klok die het verzoek op dat moment ziet (bij de replay de opgenomen tijd).
// Bij de replay (DTR_DATE_FILE) staat per clientpoort de opgenomen Date-seconde in dat bestand; dan is de header exact
// de opgenomen. Bij de opname (of zonder die variabele) is het de echte tijd.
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
    else // nog niet verbonden (uitgaande TLS): opnemen zodra de verbinding er is, vóór de data
      this.once("connect", () => plainSend(this, "S", data)); // fd bestaat pas na de TCP-connect, vóór de SSL_write
  }
  const inbound = als.getStore();
  if (inbound && inbound !== this) {
    if (this.localPort) {
      label(this, inbound);
    } else {
      // nog aan het verbinden: de schrijfactie uitstellen tot na het label, zodat het label altijd vóór de data komt
      this.once("connect", () => { label(this, inbound); write.apply(this, args); });
      return true;
    }
  }
  return write.apply(this, args);
};
