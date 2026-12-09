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
	void asksForTheRestOfAPartialBundleOnceADay() throws Exception {
		bundles.put(HAVE, bundle(HAVE, "鉄の歯車", 0.5));
		states.put(HAVE, "partial");
		Fetcher.Result first = fetcher().run(List.of(HAVE));
		assertEquals(List.of(1, 1), List.of(first.fresh, first.requested));
		// 送るのは、束を取る時と同じ SHA-1 と言語だけ
		assertEquals(List.of("{\"locale\":\"ja_jp\",\"jars\":[\"" + HAVE + "\"]}"), bodies);
		assertEquals(List.of("GET /v1/bundle/ja_jp/" + HAVE + ".json", "POST /v1/request"), calls);
		// 束の記録はそのまま（次に確かめる時、変わっていなければ 304 になる）
		Store.Check check = store.loadState("ja_jp").get(HAVE);
		assertEquals("partial", check.status);
		assertNotNull(check.etag);
		assertEquals(now, check.asked);

		// 2 時間後: 束は確かめ直すが、訳は頼み直さない
		calls.clear();
		now += 2 * 3600;
		Fetcher.Result later = fetcher().run(List.of(HAVE));
		assertEquals(List.of(0, 1, 0), List.of(later.fresh, later.same, later.requested));
		assertEquals(List.of("GET /v1/bundle/ja_jp/" + HAVE + ".json"), calls);
		// 「更新を確認」でも、1 日たつまでは頼み直さない
		calls.clear();
		fetcher().run(List.of(HAVE), true);
		assertEquals(List.of("GET /v1/bundle/ja_jp/" + HAVE + ".json"), calls);

		// 1 日たつと、もう一度頼む
		calls.clear();
		now += 23 * 3600;
		assertEquals(1, fetcher().run(List.of(HAVE)).requested);
		assertEquals(List.of("GET /v1/bundle/ja_jp/" + HAVE + ".json", "POST /v1/request"), calls);

		// そろった束は頼まない
		calls.clear();
		now += 25 * 3600;
		bundles.put(HAVE, bundle(HAVE, "鉄の歯車", 1.0));
		assertEquals(List.of(1, 0), List.of(fetcher().run(List.of(HAVE)).fresh, 0));
		assertEquals(List.of("GET /v1/bundle/ja_jp/" + HAVE + ".json"), calls);

		// 前の版が書いた記録（頼んだ時刻が無い）も読める。頼んだことが無い扱いになる
		java.nio.file.Files.writeString(dir.resolve("langfill").resolve("state-ja_jp.json"),
				"{\"" + NONE + "\":{\"checked\":5,\"etag\":\"x\",\"status\":\"partial\"}}");
		assertEquals(0, store.loadState("ja_jp").get(NONE).asked);
	}

	@Test
	void forcedCheckAsksAboutEveryJarAndShowsUpInTheStatus() {
		bundles.put(HAVE, bundle(HAVE, "鉄の歯車", 1.0));
		states.put(NONE, "queued");
		states.put(GONE, "unavailable");
		fetcher().run(List.of(HAVE, NONE, GONE));
		calls.clear();
		// 画面の「更新を確認」: 前に確かめた直後でも、全部の jar を確かめる。変わっていない束は 304
		Fetcher.Result forced = fetcher().run(List.of(HAVE, NONE, GONE), true);
		assertEquals(List.of(0, 1, 0), List.of(forced.fresh, forced.same, forced.skipped));
		assertEquals(4, calls.size());
		assertEquals(Fetcher.Stop.NONE, forced.stop);

		// 手元の束と、サーバーに確かめた記録から、画面に出す状態を作る
		Map<String, ModStatus.Info> infos = new HashMap<>();
		store.loadBundles("ja_jp", List.of(HAVE, NONE, GONE)).forEach((sha1, b) -> infos.put(sha1, ModStatus.Info.of(b)));
		Map<String, String> names = new java.util.LinkedHashMap<>();
		names.put(GONE, "Zeta");
		names.put(NONE, "beta");
		names.put(HAVE, "Alpha");
		List<ModStatus.Row> rows = ModStatus.rows(names, infos, store.loadState("ja_jp"), java.util.Set.of());
		assertEquals(List.of("Alpha", "beta", "Zeta"), rows.stream().map(ModStatus.Row::name).toList());  // 訳がある物が上
		assertEquals(List.of(ModStatus.State.TRANSLATED, ModStatus.State.QUEUED, ModStatus.State.UNAVAILABLE),
				rows.stream().map(ModStatus.Row::state).toList());
		assertEquals(List.of(1, 100, List.of("demo"), false),
				List.of(rows.get(0).translations(), rows.get(0).percent(), rows.get(0).namespaces(), rows.get(0).disabled()));
		assertTrue(ModStatus.rows(names, infos, Map.of(), java.util.Set.of("demo")).get(0).disabled());
		ModStatus.Summary summary = ModStatus.summary(rows);
		assertEquals(List.of(3, 1, 1, 0), List.of(summary.total(), summary.count(ModStatus.State.TRANSLATED),
				summary.count(ModStatus.State.UNAVAILABLE), summary.count(ModStatus.State.COMPLETE)));
	}

	@Test
	void statusFollowsTheBundleAndTheLastAnswer() {
		ModStatus.Info some = new ModStatus.Info(5, 0.42, List.of("a"));
		assertEquals(ModStatus.State.PARTIAL, ModStatus.state(some, null));
		assertEquals(ModStatus.State.TRANSLATED, ModStatus.state(new ModStatus.Info(5, 1.0, List.of("a")), null));
		// 束はあるが訳が 0 個: そろっていれば「足りない訳なし」、途中なら「まだ訳が無い」（列に入っているとは言わない）
		assertEquals(ModStatus.State.COMPLETE, ModStatus.state(new ModStatus.Info(0, 1.0, List.of()), null));
		assertEquals(ModStatus.State.UNTRANSLATED, ModStatus.state(new ModStatus.Info(0, 0.0, List.of()), null));
		Store.Check check = new Store.Check();
		assertEquals(ModStatus.State.UNKNOWN, ModStatus.state(null, check));
		assertEquals(ModStatus.State.UNKNOWN, ModStatus.state(null, null));
		for (Map.Entry<String, ModStatus.State> e : Map.of("queued", ModStatus.State.QUEUED, "partial", ModStatus.State.QUEUED,
				"refused", ModStatus.State.REFUSED, "failed", ModStatus.State.FAILED, "unavailable", ModStatus.State.UNAVAILABLE,
				"unknown", ModStatus.State.UNKNOWN, "???", ModStatus.State.UNKNOWN).entrySet()) {
			check.status = e.getKey();
			assertEquals(e.getValue(), ModStatus.state(null, check), e.getKey());
		}
		ModStatus.Row row = ModStatus.rows(Map.of("x", "X"), Map.of("x", some), Map.of(), java.util.Set.of()).get(0);
		assertEquals(42, row.percent());
	}

	@Test
	void sharedNamespacesAreNotToggledWithOneMod() {
		// 2 つの jar が同じ名前空間（中に入っているライブラリなど）を持つ時、切り替えの対象は、その jar だけの名前空間
		Map<String, String> names = new java.util.LinkedHashMap<>();
		names.put("a", "A");
		names.put("b", "B");
		names.put("c", "C");
		Map<String, ModStatus.Info> infos = Map.of(
				"a", new ModStatus.Info(5, 1.0, List.of("a", "lib")),
				"b", new ModStatus.Info(5, 1.0, List.of("b", "lib")),
				"c", new ModStatus.Info(5, 1.0, List.of("lib")));  // 自分だけの名前空間が無い jar は、束の全部
		java.util.function.Function<java.util.Set<String>, List<String>> shown = disabled -> ModStatus
				.rows(names, infos, Map.of(), disabled).stream().map(r -> r.name() + (r.disabled() ? "-" : "+")).toList();
		List<ModStatus.Row> rows = ModStatus.rows(names, infos, Map.of(), java.util.Set.of());
		assertEquals(List.of(List.of("a"), List.of("b"), List.of("lib")), rows.stream().map(ModStatus.Row::namespaces).toList());
		// A を切っても B は切れない。A を切る → B を切る → A を戻す、の後も、表示と設定が合う
		assertEquals(List.of("A-", "B+", "C+"), shown.apply(java.util.Set.of("a")));
		assertEquals(List.of("A+", "B-", "C+"), shown.apply(java.util.Set.of("b")));
		assertEquals(List.of("A+", "B+", "C-"), shown.apply(java.util.Set.of("lib")));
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
		assertEquals(Fetcher.Stop.RATE_LIMITED, busy.stop);

		calls.clear();
		bundleStatus = 500;
		List<String> many = new ArrayList<>();
		for (char c = 'a'; c <= 'f'; c++) {
			many.add(String.valueOf(c).repeat(40));
		}
		Fetcher.Result down = fetcher().run(many);
		assertEquals(3, calls.size());  // 3 回続けて失敗したらやめる。依頼も出さない
		assertNotNull(down.stopped);
		assertEquals(Fetcher.Stop.UNREACHABLE, down.stop);

		// jar が少なくて 3 回に届かない時も、1 つも答えが無ければ「つながらない」と分かる
		Fetcher.Result few = fetcher().run(List.of(HAVE, NONE), true);
		assertNull(few.stopped);
		assertEquals(List.of(2, Fetcher.Stop.UNREACHABLE), List.of(few.failed, few.stop));
		// 1 つでも答えがあれば、つながっている
		bundleStatus = 0;
		bundles.put(HAVE, bundle(HAVE, "鉄の歯車", 1.0));
		assertEquals(Fetcher.Stop.NONE, fetcher().run(List.of(HAVE, NONE), true).stop);
	}

	@Test
	void wrapsJapaneseWithEnglishWordsInIt() {
		java.util.function.ToIntFunction<String> width = String::length;  // 1 文字 = 幅 1
		// 英語の単語の途中では切らない。それ以外は文字の間で切る。行の頭に句読点・閉じかっこを置かない
		assertEquals(List.of("LangFill は、", "入っている MOD で", "日本語がない文章を補い", "ます。"),
				Wrap.wrap("LangFill は、入っている MOD で日本語がない文章を補います。", 11, width));
		assertEquals(List.of("「LangFill」", "をオフにします。"), Wrap.wrap("「LangFill」をオフにします。", 10, width));
		// 英語だけの文は、空白で切る。行の頭と終わりの空白は捨てる
		assertEquals(List.of("It sends", "the SHA-1", "of each", "jar."), Wrap.wrap("It sends the SHA-1 of each jar.", 9, width));
		// 幅より長い単語は、その行にそのまま置く。改行はそのまま
		assertEquals(List.of("a", "supercalifragilistic", "b", "", "c"), Wrap.wrap("a supercalifragilistic b\n\nc", 5, width));
	}

	@Test
	void urlMustBeHttp() {
		assertThrows(IllegalArgumentException.class,
				() -> new Fetcher(store, "file:///etc/passwd", "ja_jp", "x", () -> now, message -> { }));
		assertThrows(IllegalArgumentException.class,
				() -> new Fetcher(store, "not a url", "ja_jp", "x", () -> now, message -> { }));
	}
}
