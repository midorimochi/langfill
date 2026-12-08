package midorimoti.langfill.core;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

/** 束の取得のテスト。このPCの中に立てた偽物のサーバーとだけ話す。 */
class FetcherTest {
	static final String HAVE = "a".repeat(40);
	static final String NONE = "b".repeat(40);
	static final String GONE = "c".repeat(40);

	@TempDir
	Path dir;
	HttpServer server;
	Store store;
	long now = 1_000_000;
	final List<String> calls = new ArrayList<>();
	final List<String> bodies = new ArrayList<>();
	final List<String> agents = new ArrayList<>();
	final Map<String, String> bundles = new HashMap<>();   // SHA-1 → 束の JSON
	final Map<String, String> states = new HashMap<>();    // SHA-1 → 依頼の答え
	int bundleStatus = 0;  // 0 でなければ、束の答えをこの番号にする

	@BeforeEach
	void start() throws Exception {
		store = new Store(dir.resolve("langfill"));
		server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
		server.createContext("/", exchange -> {
			String path = exchange.getRequestURI().getPath();
			calls.add(exchange.getRequestMethod() + " " + path);
			agents.add(exchange.getRequestHeaders().getFirst("User-Agent"));
			String body = new String(exchange.getRequestBody().readAllBytes(), StandardCharsets.UTF_8);
			byte[] answer = new byte[0];
			int status = 404;
			if (path.startsWith("/v1/bundle/ja_jp/")) {
				String sha1 = path.substring("/v1/bundle/ja_jp/".length(), path.length() - ".json".length());
				String json = bundles.get(sha1);
				if (bundleStatus != 0) {
					status = bundleStatus;
				} else if (json != null) {
					String tag = "\"" + Integer.toHexString(json.hashCode()) + "\"";
					exchange.getResponseHeaders().add("ETag", tag);
					if (tag.equals(exchange.getRequestHeaders().getFirst("If-None-Match"))) {
						status = 304;
					} else {
						status = 200;
						answer = json.getBytes(StandardCharsets.UTF_8);
					}
				}
			} else if (path.equals("/v1/request")) {
				bodies.add(body);
				StringBuilder out = new StringBuilder("{\"jars\":{");
				states.forEach((k, v) -> out.append(out.length() > 9 ? "," : "").append("\"").append(k).append("\":\"").append(v).append("\""));
				answer = out.append("}}").toString().getBytes(StandardCharsets.UTF_8);
				status = 200;
			}
			exchange.sendResponseHeaders(status, status == 304 || answer.length == 0 ? -1 : answer.length);
			if (answer.length > 0 && status != 304) {
				exchange.getResponseBody().write(answer);
			}
			exchange.close();
		});
		server.start();
	}

	@AfterEach
	void stop() {
		server.stop(0);
	}

	Fetcher fetcher() {
		return new Fetcher(store, "http://127.0.0.1:" + server.getAddress().getPort() + "/", "ja_jp", "LangFill/test",
				() -> now, message -> { });
	}

	static String bundle(String jar, String japanese, double complete) {
		return "{\"format\":1,\"locale\":\"ja_jp\",\"jar\":\"" + jar + "\",\"version\":\"v\",\"total\":1,\"done\":1,\"complete\":"
				+ complete + ",\"entries\":{\"demo\":{" + CoreTest.entry("k", "Iron Gear", japanese) + "}}}";
	}

	@Test
	void fetchesSavesAndAsksForTheRest() {
		bundles.put(HAVE, bundle(HAVE, "鉄の歯車", 1.0));
		states.put(NONE, "queued");
		states.put(GONE, "unavailable");
		Fetcher.Result result = fetcher().run(List.of(HAVE, NONE, GONE));
		assertEquals(List.of(1, 1, 1), List.of(result.fresh, result.requested, result.missing));
		assertNull(result.stopped);
		assertNotNull(store.readBundle("ja_jp", HAVE));
		// 送るのは言語と SHA-1 だけ
		assertEquals(List.of("{\"locale\":\"ja_jp\",\"jars\":[\"" + NONE + "\",\"" + GONE + "\"]}"), bodies);
		assertEquals(List.of("GET /v1/bundle/ja_jp/" + HAVE + ".json", "GET /v1/bundle/ja_jp/" + NONE + ".json",
				"GET /v1/bundle/ja_jp/" + GONE + ".json", "POST /v1/request"), calls);
		assertTrue(agents.stream().allMatch("LangFill/test"::equals));

		// すぐにもう一度動かしても、サーバーには聞かない
		calls.clear();
		Fetcher.Result again = fetcher().run(List.of(HAVE, NONE, GONE));
		assertEquals(3, again.skipped);
		assertEquals(List.of(), calls);

		// 11 分たつと、頼んだ jar だけを確かめ直す。その間に訳ができていれば取る
		now += 11 * 60;
		bundles.put(NONE, bundle(NONE, "鉄の歯車", 0.5));
		Fetcher.Result later = fetcher().run(List.of(HAVE, NONE, GONE));
		assertEquals(List.of("GET /v1/bundle/ja_jp/" + NONE + ".json"), calls);
		assertEquals(1, later.fresh);
		assertEquals("partial", store.loadState("ja_jp").get(NONE).status);

		// 1 日たつと、そろった束も確かめ直す。変わっていなければ 304 で、中身は送られない
		calls.clear();
		now += 25 * 3600;
		Fetcher.Result nextDay = fetcher().run(List.of(HAVE));
		assertEquals(List.of(0, 1), List.of(nextDay.fresh, nextDay.same));
		// 入っていない jar の記録は消える
		assertEquals(java.util.Set.of(HAVE), store.loadState("ja_jp").keySet());
	}

	@Test
	void changedBundleReplacesTheSavedOne() {
		bundles.put(HAVE, bundle(HAVE, "鉄の歯車", 1.0));
		fetcher().run(List.of(HAVE));
		now += 25 * 3600;
		bundles.put(HAVE, bundle(HAVE, "アイアンギア", 1.0));
		assertEquals(1, fetcher().run(List.of(HAVE)).fresh);
		assertEquals("アイアンギア", store.readBundle("ja_jp", HAVE).entries().get("demo").get("k").t());
	}

	@Test
	void bundleForAnotherJarIsNotSaved() {
		bundles.put(HAVE, bundle(NONE, "鉄の歯車", 1.0));  // 頼んだ jar と違う束が返ってきた
		Fetcher.Result result = fetcher().run(List.of(HAVE));
		assertEquals(0, result.fresh);
		assertNull(store.readBundle("ja_jp", HAVE));
		assertNull(store.readBundle("ja_jp", NONE));
	}

	@Test
	void stopsWhenTheServerIsBusyOrDown() {
		bundleStatus = 429;
		Fetcher.Result busy = fetcher().run(List.of(HAVE, NONE, GONE));
		assertEquals(1, calls.size());  // 1 回で止める
		assertNotNull(busy.stopped);

		calls.clear();
		bundleStatus = 500;
		List<String> many = new ArrayList<>();
		for (char c = 'a'; c <= 'f'; c++) {
			many.add(String.valueOf(c).repeat(40));
		}
		Fetcher.Result down = fetcher().run(many);
		assertEquals(3, calls.size());  // 3 回続けて失敗したらやめる。依頼も出さない
		assertNotNull(down.stopped);
	}

	@Test
	void urlMustBeHttp() {
		assertThrows(IllegalArgumentException.class,
				() -> new Fetcher(store, "file:///etc/passwd", "ja_jp", "x", () -> now, message -> { }));
		assertThrows(IllegalArgumentException.class,
				() -> new Fetcher(store, "not a url", "ja_jp", "x", () -> now, message -> { }));
	}
}
