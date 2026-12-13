import com.sun.net.httpserver.*; import java.net.*; import java.nio.*; import java.nio.channels.*; import java.io.*;
public class ChanOut { public static void main(String[] a) throws Exception {
  int dep = Integer.parseInt(System.getenv("DEP_PORT"));
  HttpServer http = HttpServer.create(new InetSocketAddress("127.0.0.1", Integer.parseInt(a[0])), 64);
  http.createContext("/", x -> {
    String q = x.getRequestURI().getQuery() == null ? "x" : x.getRequestURI().getQuery();
    String rep;
    try (SocketChannel ch = SocketChannel.open(new InetSocketAddress("127.0.0.1", dep))) {
      ch.write(ByteBuffer.wrap(("SET " + q + "\n").getBytes()));
      ByteBuffer b = ByteBuffer.allocate(512); StringBuilder sb = new StringBuilder();
      while (sb.indexOf("\n") < 0) { b.clear(); if (ch.read(b) < 0) break; b.flip(); sb.append(new String(b.array(), 0, b.limit())); }
      rep = sb.toString().trim();
    }
    byte[] body = ("R " + rep).getBytes(); x.getResponseHeaders().set("Connection", "close");
    x.sendResponseHeaders(200, body.length); x.getResponseBody().write(body); x.close();
  });
  http.start(); }}
