// Zelfde race als race_app.py, in Java en zonder libraries (rauwe RESP). Gebruik: java -cp . RaceApp PORT
import com.sun.net.httpserver.HttpServer;
import java.io.*;
import java.net.*;

public class RaceApp {
    static class Redis implements Closeable {
        final Socket socket;
        final InputStream in;
        final OutputStream out;

        Redis() throws IOException {
            socket = new Socket(System.getenv().getOrDefault("REDIS_HOST", "127.0.0.1"),
                    Integer.parseInt(System.getenv().getOrDefault("REDIS_PORT", "6379")));
            in = new BufferedInputStream(socket.getInputStream());
            out = socket.getOutputStream();
        }

        String line() throws IOException {
            StringBuilder b = new StringBuilder();
            for (int c; (c = in.read()) != '\n'; ) {
                if (c < 0) throw new EOFException();
                if (c != '\r') b.append((char) c);
            }
            return b.toString();
        }

        String cmd(String... a) throws IOException {
            StringBuilder s = new StringBuilder("*" + a.length + "\r\n");
            for (String x : a) s.append("$" + x.length() + "\r\n" + x + "\r\n");
            out.write(s.toString().getBytes());
            String head = line();
            return head.startsWith("$") && !head.startsWith("$-1") ? line() : "";
        }

        public void close() throws IOException {
            socket.close();
        }
    }

    static String buy(Redis redis) throws IOException, InterruptedException {
        String v = redis.cmd("GET", "stock");
        int stock = v.isEmpty() ? 0 : Integer.parseInt(v);
        if (stock <= 0) return "sold-out";
        Thread.sleep(5); // bewust venster: de andere service leest nu dezelfde waarde
        redis.cmd("SET", "stock", String.valueOf(stock - 1));
        return "ok";
    }

    public static void main(String[] args) throws Exception {
        // THREADED=1: verzoeken overlappen en elk verzoek krijgt zijn eigen Redis-verbinding
        boolean threaded = "1".equals(System.getenv("THREADED"));
        Redis shared = threaded ? null : new Redis();
        HttpServer http = HttpServer.create(new InetSocketAddress("0.0.0.0", Integer.parseInt(args[0])), 64);
        // zonder executor: één verzoek tegelijk, de race zit tussen A en B
        if (threaded) http.setExecutor(java.util.concurrent.Executors.newCachedThreadPool());
        http.createContext("/", x -> {
            try {
                String body;
                if (threaded) {
                    try (Redis own = new Redis()) {
                        body = buy(own);
                    }
                } else {
                    body = buy(shared);
                }
                x.getResponseHeaders().set("Connection", "close");
                x.sendResponseHeaders(200, body.length());
                x.getResponseBody().write(body.getBytes());
            } catch (InterruptedException e) {
                throw new IOException(e);
            } finally {
                x.close();
            }
        });
        http.start();
    }
}
