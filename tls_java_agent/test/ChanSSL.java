import com.sun.net.httpserver.*;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.ByteBuffer;
import java.nio.channels.SocketChannel;
import java.nio.charset.StandardCharsets;
import javax.net.ssl.*;

// HttpServer: per verzoek een TLS-verbinding (SSLEngine over een SocketChannel) naar Dep (DEP_PORT).
public class ChanSSL {
    static final int DEP = Integer.parseInt(System.getenv("DEP_PORT"));

    public static void main(String[] a) throws Exception {
        HttpServer http = HttpServer.create(new InetSocketAddress("127.0.0.1", Integer.parseInt(a[0])), 64);
        http.createContext("/", x -> {
            String q = x.getRequestURI().getQuery() == null ? "x" : x.getRequestURI().getQuery();
            String rep;
            try {
                rep = ask("SET " + q);
            } catch (Exception ex) {
                rep = "fout " + ex;
                try (java.io.PrintWriter w = new java.io.PrintWriter(new java.io.FileWriter("/root/javatls/chan_err.log", true))) {
                    ex.printStackTrace(w);
                } catch (IOException ignored) {
                }
            }
            byte[] body = ("R " + rep).getBytes();
            x.getResponseHeaders().set("Connection", "close");
            x.sendResponseHeaders(200, body.length);
            x.getResponseBody().write(body);
            x.close();
        });
        http.start();
    }

    static String ask(String line) throws Exception {
        SSLEngine e = SSLContext.getDefault().createSSLEngine("localhost", DEP);
        e.setUseClientMode(true);
        SSLSession ses = e.getSession();
        ByteBuffer myNet = ByteBuffer.allocate(ses.getPacketBufferSize());
        ByteBuffer peerNet = ByteBuffer.allocate(ses.getPacketBufferSize());
        ByteBuffer peerApp = ByteBuffer.allocate(ses.getApplicationBufferSize());
        try (SocketChannel ch = SocketChannel.open(new InetSocketAddress("127.0.0.1", DEP))) {
            e.beginHandshake();
            SSLEngineResult.HandshakeStatus hs = e.getHandshakeStatus();
            boolean needRead = true;
            while (hs != SSLEngineResult.HandshakeStatus.FINISHED
                    && hs != SSLEngineResult.HandshakeStatus.NOT_HANDSHAKING) {
                switch (hs) {
                    case NEED_WRAP: {
                        myNet.clear();
                        SSLEngineResult r = e.wrap(ByteBuffer.allocate(0), myNet);
                        myNet.flip();
                        while (myNet.hasRemaining()) ch.write(myNet);
                        hs = r.getHandshakeStatus();
                        break;
                    }
                    case NEED_UNWRAP: {
                        if (needRead || peerNet.position() == 0) {
                            if (ch.read(peerNet) < 0) throw new IOException("eof in handshake");
                        }
                        peerNet.flip();
                        SSLEngineResult r = e.unwrap(peerNet, peerApp);
                        peerNet.compact();
                        needRead = r.getStatus() == SSLEngineResult.Status.BUFFER_UNDERFLOW;
                        hs = r.getHandshakeStatus();
                        break;
                    }
                    case NEED_TASK: {
                        Runnable t;
                        while ((t = e.getDelegatedTask()) != null) t.run();
                        hs = e.getHandshakeStatus();
                        break;
                    }
                    default:
                        throw new IllegalStateException("handshake: " + hs);
                }
            }
            // app-data: wrap en één channel-write per verzoek
            ByteBuffer myApp = ByteBuffer.wrap((line + "\n").getBytes());
            myNet.clear();
            e.wrap(myApp, myNet);
            myNet.flip();
            while (myNet.hasRemaining()) ch.write(myNet);
            // antwoord: lezen en unwrappen tot de regel compleet is
            StringBuilder sb = new StringBuilder();
            while (sb.indexOf("\n") < 0) {
                if (ch.read(peerNet) < 0) break;
                peerNet.flip();
                while (peerNet.hasRemaining()) {
                    SSLEngineResult r = e.unwrap(peerNet, peerApp);
                    if (r.bytesConsumed() == 0 && r.bytesProduced() == 0) break;
                    peerApp.flip();
                    sb.append(StandardCharsets.UTF_8.decode(peerApp));
                    peerApp.clear();
                }
                peerNet.compact();
            }
            return sb.toString().trim();
        }
    }
}
