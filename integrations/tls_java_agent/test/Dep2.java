import java.io.*; import java.net.*;
public class Dep2 { public static void main(String[] a) throws Exception {
  try (ServerSocket ss = new ServerSocket(Integer.parseInt(a[0]))) { while (true) { Socket s = ss.accept();
    BufferedReader r = new BufferedReader(new InputStreamReader(s.getInputStream())); OutputStream o = s.getOutputStream(); String l;
    while ((l = r.readLine()) != null) { o.write(("+OK " + l + "\n").getBytes()); o.flush(); } s.close(); } } } }
