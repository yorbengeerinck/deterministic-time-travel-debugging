// Testdienst in Node.js. Gebruik:
//   node nodedemo.js server PORT CONNS
//   node nodedemo.js client PORT MSGS HOST
const net = require('net');

const [mode, port, a, host] = process.argv.slice(2);

if (mode === 'server') {
  const conns = Number(a);
  let done = 0;
  const srv = net.createServer((sock) => {
    sock.on('data', () => {});
    sock.on('close', () => { if (++done === conns) srv.close(); });
  });
  srv.listen(Number(port), '0.0.0.0', () => console.log(`PIDS server=${process.pid}`));
} else if (mode === 'client') {
  const msgs = Number(a);
  const sock = net.connect(Number(port), host, () => {
    console.log(`PIDS client=${process.pid}`);
    for (let j = 0; j < msgs; j++) sock.write(`n bericht ${j}`);
    sock.write('x'.repeat(200));
    sock.end(() => console.log(`klaar: 1 client, ${msgs} berichten`));
  });
} else {
  console.error('gebruik: node nodedemo.js server PORT CONNS | client PORT MSGS HOST');
  process.exit(2);
}
