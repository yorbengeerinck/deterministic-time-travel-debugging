import javax.net.ssl.*; import java.io.*;
public class Dep { public static void main(String[] a) throws Exception {
  SSLServerSocket ss = (SSLServerSocket) SSLServerSocketFactory.getDefault().createServerSocket(Integer.parseInt(a[0]));
  while (true) { try (SSLSocket s = (SSLSocket) ss.accept()) {
    BufferedReader r = new BufferedReader(new InputStreamReader(s.getInputStream()));
    OutputStream o = s.getOutputStream(); String line;
    while ((line = r.readLine()) != null) { o.write(("+OK " + line + "\n").getBytes()); o.flush(); }
  } } } }
