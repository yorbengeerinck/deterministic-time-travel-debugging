// Zelfde race als race_app.js, maar de Redis-verbinding gaat over TLS (tls.connect).
// Gebruik: REDIS_PORT=6393 REDIS_CA=ca.crt node race_redis_tls.js PORT
"use strict";
const http = require("http");
const tls = require("tls");
const net = require("net");

function connect() {
  // REDIS_CA: het (zelfondertekende) testcertificaat van de Redis-server; de verificatie blijft aan.
  // DEP_PLAIN=1: klare tekst (bij de replay: de stub spreekt al ontsleutelde data, de service hoeft geen TLS).
  const opts = { host: process.env.REDIS_HOST || "127.0.0.1", port: Number(process.env.REDIS_PORT || 6393) };
  const sock = process.env.DEP_PLAIN === "1" ? net.connect(opts)
    : tls.connect({ ...opts, servername: "localhost", ca: require("fs").readFileSync(process.env.REDIS_CA) });
  let buf = "", waiting = null;
  sock.on("data", (d) => {
    buf += d;
    const m = buf.match(/^(\$-1\r\n|\$\d+\r\n[^\r]*\r\n|\+[^\r]*\r\n)/);
    if (m && waiting) {
      buf = buf.slice(m[0].length);
      const w = waiting;
      waiting = null;
      w(m[0]);
    }
  });
  const cmd = (...a) => new Promise((ok) => {
    waiting = ok;
    sock.write(`*${a.length}\r\n` + a.map((x) => `$${String(x).length}\r\n${x}\r\n`).join(""));
  });
  return { cmd, end: () => sock.end() };
}

const threaded = process.env.THREADED === "1";
const shared = threaded ? null : connect();

async function buy({ cmd }) {
  const r = await cmd("GET", "stock");
  const stock = r.startsWith("$-1") ? 0 : Number(r.split("\r\n")[1]);
  if (stock <= 0) return "sold-out";
  await new Promise((ok) => setTimeout(ok, 5));
  await cmd("SET", "stock", stock - 1);
  return "ok";
}

let queue = Promise.resolve();
http.createServer((req, res) => {
  const answer = (body) => {
    res.writeHead(200, { "Content-Length": body.length });
    res.end(body);
  };
  if (threaded) {
    const own = connect();
    buy(own).then((body) => { own.end(); answer(body); });
  } else {
    queue = queue.then(() => buy(shared)).then(answer);
  }
}).listen(Number(process.argv[2]), "0.0.0.0", () => console.log(`PIDS service=${process.pid}`));
