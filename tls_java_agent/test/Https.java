import com.sun.net.httpserver.*; import javax.net.ssl.*; import java.io.*; import java.net.*; import java.security.*;
public class Https { public static void main(String[] a) throws Exception {
  KeyStore ks = KeyStore.getInstance("PKCS12"); ks.load(new FileInputStream("ks.p12"), "changeit".toCharArray());
  KeyManagerFactory kmf = KeyManagerFactory.getInstance("SunX509"); kmf.init(ks, "changeit".toCharArray());
  SSLContext ctx = SSLContext.getInstance("TLS"); ctx.init(kmf.getKeyManagers(), null, null);
  HttpsServer s = HttpsServer.create(new InetSocketAddress("127.0.0.1", Integer.parseInt(a[0])), 0);
  s.setHttpsConfigurator(new HttpsConfigurator(ctx));
  s.createContext("/", ex -> { byte[] b = "ECHO-JAVA".getBytes(); ex.sendResponseHeaders(200, b.length); ex.getResponseBody().write(b); ex.close(); });
  s.start(); Thread.sleep(60000); s.stop(0); } }
