import javax.net.ssl.*; import java.io.*; import java.net.*;
public class Client { public static void main(String[] a) throws Exception {
  int port = Integer.parseInt(a[0]), dep = Integer.parseInt(System.getenv("DEP_PORT"));
  boolean plain = System.getenv("DEP_PLAIN") != null;
  try (ServerSocket ss = new ServerSocket(port)) { while (true) { try (Socket c = ss.accept()) {
    String req = new BufferedReader(new InputStreamReader(c.getInputStream())).readLine();
    String rep = ask(req, dep, plain);
    OutputStream o = c.getOutputStream(); o.write(("R " + rep + "\n").getBytes()); o.flush();
  } } } }
  static String ask(String req, int dep, boolean plain) throws IOException {
    Socket s = plain ? new Socket("127.0.0.1", dep) : SSLSocketFactory.getDefault().createSocket("127.0.0.1", dep);
    try (s) { OutputStream o = s.getOutputStream(); o.write((req + "\n").getBytes()); o.flush();
      return new BufferedReader(new InputStreamReader(s.getInputStream())).readLine(); }
  } }
