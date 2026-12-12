// Variant van race_app.js met een verbindingspool en willekeurig voorwerk per verzoek (JITTER ms).
// Hiermee lopen verzoeken door elkaar heen: de volgorde van aankomst is niet de volgorde van de Redis-aanroep.
// Gebruik: POOL=4 JITTER=10 REDIS_PORT=6490 node race_pool.js PORT
const http = require("http");
const net = require("net");

function connect() {
  const sock = net.connect(Number(process.env.REDIS_PORT || 6379), process.env.REDIS_HOST || "127.0.0.1");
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

const POOL = Number(process.env.POOL || 4), JITTER = Number(process.env.JITTER || 10);
const free = [], waiters = [];
for (let i = 0; i < POOL; i++) free.push(connect());
const acquire = () => new Promise((ok) => {
  const c = free.pop();
  if (c) ok(c); else waiters.push(ok);
});
const release = (c) => {
  const w = waiters.shift();
  if (w) w(c); else free.push(c);
};

async function buy() {
  await new Promise((ok) => setTimeout(ok, Math.random() * JITTER)); // voorwerk van ongelijke lengte
  const c = await acquire();
  try {
    const r = await c.cmd("GET", "stock");
    const stock = r.startsWith("$-1") ? 0 : Number(r.split("\r\n")[1]);
    if (stock <= 0) return "sold-out";
    await new Promise((ok) => setTimeout(ok, 5));
    await c.cmd("SET", "stock", stock - 1);
    return "ok";
  } finally {
    release(c);
  }
}

http.createServer((req, res) => {
  buy().then((body) => {
    res.writeHead(200, { "Content-Length": body.length });
    res.end(body);
  });
}).listen(Number(process.argv[2]), "0.0.0.0", () => console.log(`PIDS service=${process.pid}`));
