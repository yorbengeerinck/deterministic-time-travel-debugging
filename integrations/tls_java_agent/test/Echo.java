import javax.net.ssl.*; import java.io.*; import java.security.*;
public class Echo { public static void main(String[] a) throws Exception {
  SSLServerSocket ss = (SSLServerSocket) SSLServerSocketFactory.getDefault().createServerSocket(a.length > 0 ? Integer.parseInt(a[0]) : 8443);
  for (int i=0;i<2;i++) { try (SSLSocket s=(SSLSocket) ss.accept()) {
    BufferedReader r = new BufferedReader(new InputStreamReader(s.getInputStream()));
    String line = r.readLine(); OutputStream o = s.getOutputStream(); o.write(("ECHO "+line+"\n").getBytes()); o.flush(); } }
  ss.close(); } }
