// Zelfde race als race_app.js, maar met Express als webframework. Gebruik: node race_express.js PORT
// Vereist: express in express_app/node_modules (npm install express@4 in express_app/).
"use strict";
const express = require("./express_app/node_modules/express");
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

const threaded = process.env.THREADED === "1";
const shared = threaded ? null : connect();

async function buy({ cmd }) {
  const r = await cmd("GET", "stock");
  const stock = r.startsWith("$-1") ? 0 : Number(r.split("\r\n")[1]);
  if (stock <= 0) return "sold-out";
  await new Promise((ok) => setTimeout(ok, 5)); // bewust venster: de andere service leest nu dezelfde waarde
  await cmd("SET", "stock", stock - 1);
  return "ok";
}

let queue = Promise.resolve();
const app = express();
app.get("*", (req, res) => {
  const answer = (body) => res.type("text/plain").send(body);
  if (threaded) {
    const own = connect();
    buy(own).then((body) => { own.end(); answer(body); });
  } else {
    queue = queue.then(() => buy(shared)).then(answer);
  }
});
app.listen(Number(process.argv[2]), "0.0.0.0", () => console.log(`PIDS service=${process.pid}`));
