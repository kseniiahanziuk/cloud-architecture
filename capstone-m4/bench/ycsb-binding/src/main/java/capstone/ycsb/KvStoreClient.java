package capstone.ycsb;

import java.io.IOException;
import java.net.URI;
import java.net.URLEncoder;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.Map;
import java.util.Properties;
import java.util.Set;
import java.util.Vector;
import java.util.concurrent.atomic.AtomicInteger;

import org.codehaus.jackson.map.ObjectMapper;

import site.ycsb.ByteIterator;
import site.ycsb.DB;
import site.ycsb.DBException;
import site.ycsb.Status;
import site.ycsb.StringByteIterator;

/**
 * YCSB binding for the capstone kvstore (ADR 0004 API, spec: benchmarking).
 *
 * <pre>
 *   insert -> PUT    /tables/{table}/items/{key}  {"attributes": {...}}
 *   read   -> GET    /tables/{table}/items/{key}[?fields=a,b]
 *   update -> PATCH  /tables/{table}/items/{key}  {"attributes": {...}}
 *   delete -> DELETE /tables/{table}/items/{key}
 *   scan   -> NOT_IMPLEMENTED (hash partitioning keeps no key order, ADR 0006)
 * </pre>
 *
 * Properties: kv.url (coordinator base URL, default http://127.0.0.1:8080),
 * kv.timeout.ms (per request, default 10000). The table must exist with a
 * single string partition key; bench/run_ycsb.sh registers it.
 *
 * YCSB creates one instance per client thread. They share one HttpClient,
 * which keeps a pool of persistent HTTP/1.1 connections. JSON goes through
 * Jackson 1.9, which YCSB core already ships, so the binding adds no library.
 */
public class KvStoreClient extends DB {
  private static final Object LOCK = new Object();
  private static HttpClient http;
  private static final AtomicInteger ERRORS_PRINTED = new AtomicInteger();
  private static final int MAX_ERRORS_PRINTED = 20;
  private static final ObjectMapper JSON = new ObjectMapper();

  private String base;
  private Duration timeout;

  @Override
  public void init() throws DBException {
    Properties p = getProperties();
    base = p.getProperty("kv.url", "http://127.0.0.1:8080").replaceAll("/+$", "");
    timeout = Duration.ofMillis(Long.parseLong(p.getProperty("kv.timeout.ms", "10000")));
    synchronized (LOCK) {
      if (http == null) {
        http = HttpClient.newBuilder()
            .version(HttpClient.Version.HTTP_1_1)
            .connectTimeout(Duration.ofSeconds(3))
            .build();
      }
    }
  }

  static String enc(String s) {
    // URLEncoder is for forms: it writes a space as '+', which a path does not decode.
    return URLEncoder.encode(s, StandardCharsets.UTF_8).replace("+", "%20");
  }

  private String itemUrl(String table, String key) {
    return base + "/tables/" + enc(table) + "/items/" + enc(key);
  }

  private HttpResponse<String> send(HttpRequest.Builder b) throws IOException, InterruptedException {
    return http.send(b.timeout(timeout).build(), HttpResponse.BodyHandlers.ofString());
  }

  private Status status(int code, String op, String key, String body) {
    switch (code) {
      case 200:
      case 201:
      case 204:
        return Status.OK;
      case 404:
        return Status.NOT_FOUND;
      case 503:
        report(op, key, "503 " + body);
        return Status.SERVICE_UNAVAILABLE;
      default:
        report(op, key, code + " " + body);
        return Status.ERROR;
    }
  }

  private static void report(String op, String key, String what) {
    if (ERRORS_PRINTED.incrementAndGet() <= MAX_ERRORS_PRINTED) {
      System.err.println("kvstore-ycsb: " + op + " " + key + ": " + what);
    }
  }

  private Status failed(String op, String key, Exception e) {
    if (e instanceof InterruptedException) {
      Thread.currentThread().interrupt();
    }
    report(op, key, e.getClass().getSimpleName() + ": " + e.getMessage());
    return Status.ERROR;
  }

  @Override
  public Status read(String table, String key, Set<String> fields, Map<String, ByteIterator> result) {
    String url = itemUrl(table, key);
    if (fields != null && !fields.isEmpty()) {
      StringBuilder q = new StringBuilder();
      for (String f : fields) {
        q.append(q.length() == 0 ? "?fields=" : ",").append(enc(f));
      }
      url += q;
    }
    try {
      HttpResponse<String> r = send(HttpRequest.newBuilder(URI.create(url)).GET());
      Status st = status(r.statusCode(), "read", key, r.body());
      if (st.isOk() && result != null) {
        copyAttributes(r.body(), result);
      }
      return st;
    } catch (IOException | InterruptedException | IllegalArgumentException e) {
      return failed("read", key, e);
    }
  }

  @SuppressWarnings("unchecked")
  static void copyAttributes(String body, Map<String, ByteIterator> result) throws IOException {
    Map<String, Object> item = JSON.readValue(body, Map.class);
    Object attrs = item.get("attributes");
    if (attrs instanceof Map) {
      for (Map.Entry<String, Object> e : ((Map<String, Object>) attrs).entrySet()) {
        result.put(e.getKey(), new StringByteIterator(String.valueOf(e.getValue())));
      }
    }
  }

  static Map<String, String> strings(Map<String, ByteIterator> values) {
    Map<String, String> out = new LinkedHashMap<>();
    for (Map.Entry<String, ByteIterator> e : values.entrySet()) {
      out.put(e.getKey(), e.getValue().toString());
    }
    return out;
  }

  private Status write(String method, String op, String table, String key, Map<String, ByteIterator> values) {
    try {
      String body = JSON.writeValueAsString(Map.of("attributes", strings(values)));
      HttpResponse<String> r = send(HttpRequest.newBuilder(URI.create(itemUrl(table, key)))
          .header("Content-Type", "application/json")
          .method(method, HttpRequest.BodyPublishers.ofString(body, StandardCharsets.UTF_8)));
      return status(r.statusCode(), op, key, r.body());
    } catch (IOException | InterruptedException | IllegalArgumentException e) {
      return failed(op, key, e);
    }
  }

  @Override
  public Status insert(String table, String key, Map<String, ByteIterator> values) {
    return write("PUT", "insert", table, key, values);
  }

  @Override
  public Status update(String table, String key, Map<String, ByteIterator> values) {
    return write("PATCH", "update", table, key, values);
  }

  @Override
  public Status delete(String table, String key) {
    try {
      HttpResponse<String> r = send(HttpRequest.newBuilder(URI.create(itemUrl(table, key))).DELETE());
      return status(r.statusCode(), "delete", key, r.body());
    } catch (IOException | InterruptedException | IllegalArgumentException e) {
      return failed("delete", key, e);
    }
  }

  @Override
  public Status scan(String table, String startkey, int recordcount, Set<String> fields,
                     Vector<HashMap<String, ByteIterator>> result) {
    return Status.NOT_IMPLEMENTED;
  }
}
