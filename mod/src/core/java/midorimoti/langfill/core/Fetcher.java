package midorimoti.langfill.core;

import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.Collection;
import java.util.List;
import java.util.Map;
import java.util.function.Consumer;
import java.util.function.LongSupplier;

import com.google.gson.JsonArray;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

/**
 * 翻訳サーバーから束を取ってきて、手元に保存する。無い jar と、訳が途中の jar は訳を頼む。
 *
 * サーバーに送るのは、jar の SHA-1 と言語だけ（ファイル名・パス・MOD の一覧の名前は送らない）。
 * サーバーの答えは信用しない: 大きさに上限を付け、形を確かめ、保存するファイルの名前は自分で計算した SHA-1 にする。
 */
public final class Fetcher {
	/** 束 1 つの大きさの上限（バイト）。 */
	public static final int MAX_BUNDLE_BYTES = 16 * 1024 * 1024;
	private static final int MAX_REQUEST_JARS = 500;
	private static final int MAX_LOOKUP_ITEMS = 2000;
	private static final int MAX_FAILURES = 3;
	/** 訳が途中の束の jar を、もう一度頼むまでの時間（秒）。サーバーも、処理してから 1 日は列に入れ直さない */
	private static final long ASK_AGAIN = 24L * 3600;

	/** 確かめ直すまでの時間（秒）。状態ごと。 */
	private static final Map<String, Long> RECHECK = Map.of(
			"ok", 24L * 3600,          // そろった束は 1 日に 1 回まで
			"partial", 3600L,          // 途中の束は 1 時間
			"queued", 600L,            // 訳を頼んである
			"unknown", 600L,           // 頼めなかった
			"refused", 3600L,          // サーバーの上限で断られた
			"failed", 24L * 3600,      // サーバーの側で失敗した
			"unavailable", 7L * 24 * 3600);  // サーバーが jar を手に入れられなかった

	private final Store store;
	private final String base;
	private final String locale;
	private final String userAgent;
	private final LongSupplier now;
	private final Consumer<String> log;
	private final HttpClient http = HttpClient.newBuilder()
			.connectTimeout(Duration.ofSeconds(5))
			.followRedirects(HttpClient.Redirect.NEVER)
			.build();

	/** 途中でやめた理由の種類。 */
	public enum Stop {
		NONE, UNREACHABLE, RATE_LIMITED, INTERRUPTED
	}

	/** 取りに行った結果の数え上げ。 */
	public static final class Result {
		public int fresh;      // 新しく取った・中身が変わった束
		public int same;       // 変わっていなかった束
		public int skipped;    // まだ確かめ直す時刻でない jar
		public int requested;  // 訳を頼んだ jar
		public int missing;    // サーバーが持っていない（頼めない・断られたものを含む）
		public int failed;     // 確かめられなかった jar（つながらない・答えが読めない）
		public String stopped; // 途中でやめた理由（無ければ null）
		public Stop stop = Stop.NONE;  // 途中でやめた理由の種類（画面に出す時に使う）

		@Override
		public String toString() {
			return "新しい束 " + fresh + "、変わらず " + same + "、まだ確かめない " + skipped + "、訳を頼んだ " + requested
					+ "、サーバーに無い " + missing + (stopped == null ? "" : "、途中でやめた（" + stopped + "）");
		}
	}

	/**
	 * @param baseUrl サーバーの URL（http か https）
	 * @param now 今の時刻（エポックからの秒）
	 */
	public Fetcher(Store store, String baseUrl, String locale, String userAgent, LongSupplier now, Consumer<String> log) {
		URI uri = URI.create(baseUrl);
		if (uri.getHost() == null || !("http".equals(uri.getScheme()) || "https".equals(uri.getScheme()))) {
			throw new IllegalArgumentException("サーバーの URL は http か https で書く");
		}
		this.store = store;
		this.base = baseUrl.replaceAll("/+$", "");
		this.locale = locale;
		this.userAgent = userAgent;
		this.now = now;
		this.log = log;
	}

	public Result run(Collection<String> sha1s) {
		return run(sha1s, false);
	}

	/**
	 * @param force 前に確かめてからの時間に関係なく、全部の jar を確かめる（画面の「更新を確認」）
	 */
	public Result run(Collection<String> sha1s, boolean force) {
		Result result = new Result();
		Map<String, Store.Check> state = store.loadState(locale);
		state.keySet().retainAll(sha1s);  // もう入っていない jar の記録は捨てる
		List<String> unknown = new ArrayList<>();
		int failures = 0;
		for (String sha1 : sha1s) {
			Store.Check check = state.computeIfAbsent(sha1, k -> new Store.Check());
			boolean have = store.readBundle(locale, sha1) != null;
			if (!force && check.status != null && now.getAsLong() - check.checked < RECHECK.getOrDefault(check.status, 600L)
					&& (have || !"ok".equals(check.status) && !"partial".equals(check.status))) {
				result.skipped++;
				continue;
			}
			try {
				HttpRequest.Builder request = HttpRequest.newBuilder(URI.create(base + "/v1/bundle/" + locale + "/" + sha1 + ".json"))
						.timeout(Duration.ofSeconds(20)).header("User-Agent", userAgent).header("Accept", "application/json");
				if (have && check.etag != null) {
					request.header("If-None-Match", check.etag);
				}
				HttpResponse<InputStream> response = http.send(request.build(), HttpResponse.BodyHandlers.ofInputStream());
				int code = response.statusCode();
				byte[] body = readLimited(response.body(), code == 200 ? MAX_BUNDLE_BYTES : 4096);
				if (code == 200) {
					if (body == null) {
						throw new IOException("束が大きすぎる");
					}
					Bundle bundle = Bundle.parse(new InputStreamReader(new ByteArrayInputStream(body), StandardCharsets.UTF_8), locale, sha1);
					store.writeBundle(locale, sha1, body);
					check.etag = response.headers().firstValue("ETag").orElse(null);
					check.status = bundle.isComplete() ? "ok" : "partial";
					check.checked = now.getAsLong();
					result.fresh++;
				} else if (code == 304) {
					check.checked = now.getAsLong();
					result.same++;
				} else if (code == 404) {
					unknown.add(sha1);
				} else if (code == 429) {
					result.stopped = "サーバーの回数の上限";
					result.stop = Stop.RATE_LIMITED;
					break;
				} else {
					throw new IOException("サーバーの答えが " + code);
				}
				failures = 0;
			} catch (InterruptedException e) {
				Thread.currentThread().interrupt();
				result.stopped = "止められた";
				result.stop = Stop.INTERRUPTED;
				break;
			} catch (IOException | RuntimeException e) {
				result.failed++;
				if (++failures >= MAX_FAILURES) {
					result.stopped = "サーバーにつながらない: " + e;
					result.stop = Stop.UNREACHABLE;
					break;
				}
			}
		}
		if (result.stopped == null) {
			request(unknown, state, result);
			askForTheRest(sha1s, state, result);
		}
		if (result.stop == Stop.NONE && result.failed > 0 && result.fresh + result.same + unknown.size() == 0) {
			result.stop = Stop.UNREACHABLE;  // 途中でやめてはいないが、サーバーからは 1 つも答えが無かった
		}
		store.saveState(locale, state);
		return result;
	}

	/** サーバーが持っていない jar の訳を頼む。 */
	private void request(List<String> unknown, Map<String, Store.Check> state, Result result) {
		for (int from = 0; from < unknown.size(); from += MAX_REQUEST_JARS) {
			List<String> part = unknown.subList(from, Math.min(from + MAX_REQUEST_JARS, unknown.size()));
			Map<String, String> answer;
			try {
				answer = post(part);
			} catch (InterruptedException e) {
				Thread.currentThread().interrupt();
				return;
			}
			for (String sha1 : part) {
				String status = answer == null ? "unknown" : answer.getOrDefault(sha1, "unknown");
				// ready・partial は「束がある」という答え。次に確かめる時に取る
				Store.Check check = state.get(sha1);
				check.status = RECHECK.containsKey(status) ? status : "queued";
				check.checked = now.getAsLong();
				check.etag = null;
				if (answer != null) {
					check.asked = now.getAsLong();
				}
				if ("queued".equals(check.status) || "partial".equals(check.status)) {
					result.requested++;
				} else {
					result.missing++;
				}
			}
		}
	}

	/**
	 * 束はあるが訳が途中の jar の、残りの訳を頼む。同じ jar を頼むのは 1 日に 1 回まで。
	 * 束の記録（状態・ETag・確かめた時刻）は変えない。訳が増えたら、次に束を確かめた時に取れる。
	 */
	private void askForTheRest(Collection<String> sha1s, Map<String, Store.Check> state, Result result) {
		List<String> partial = new ArrayList<>();
		for (String sha1 : sha1s) {
			Store.Check check = state.get(sha1);
			if (check != null && "partial".equals(check.status) && now.getAsLong() - check.asked >= ASK_AGAIN) {
				partial.add(sha1);
			}
		}
		for (int from = 0; from < partial.size(); from += MAX_REQUEST_JARS) {
			List<String> part = partial.subList(from, Math.min(from + MAX_REQUEST_JARS, partial.size()));
			Map<String, String> answer;
			try {
				answer = post(part);
			} catch (InterruptedException e) {
				Thread.currentThread().interrupt();
				return;
			}
			if (answer == null) {
				continue;  // 通らなかった。次に動いた時にもう一度頼む
			}
			for (String sha1 : part) {
				state.get(sha1).asked = now.getAsLong();
				String status = answer.get(sha1);
				if ("partial".equals(status) || "queued".equals(status)) {
					result.requested++;
				}
			}
		}
	}

	/** 訳の依頼を送る。返すのは jar ごとの答え。通らなかった時は null。 */
	private Map<String, String> post(List<String> part) throws InterruptedException {
		try {
			JsonObject body = new JsonObject();
			body.addProperty("locale", locale);
			JsonArray jars = new JsonArray();
			part.forEach(jars::add);
			body.add("jars", jars);
			HttpRequest request = HttpRequest.newBuilder(URI.create(base + "/v1/request"))
					.timeout(Duration.ofSeconds(20)).header("User-Agent", userAgent)
					.header("Content-Type", "application/json")
					.POST(HttpRequest.BodyPublishers.ofString(body.toString(), StandardCharsets.UTF_8)).build();
			HttpResponse<InputStream> response = http.send(request, HttpResponse.BodyHandlers.ofInputStream());
			byte[] bytes = readLimited(response.body(), 1024 * 1024);
			if (response.statusCode() == 200 && bytes != null) {
				return parseStates(bytes);
			}
			log.accept("訳の依頼が通らなかった（サーバーの答えが " + response.statusCode() + "）");
		} catch (IOException | RuntimeException e) {
			log.accept("訳の依頼が通らなかった（" + e + "）");
		}
		return null;
	}

	/** {@link #lookup} の結果。 */
	public static final class Lookup {
		/** サーバーが答えを返した分の、聞いたもの（答えが前と同じだった分は入らない） */
		public final List<QuestFiller.Ask> answered = new ArrayList<>();
		/** 返ってきた訳（キー → 原文のハッシュと訳。訳があったものだけ） */
		public final Map<String, Bundle.Entry> found = new java.util.HashMap<>();
		/** 次に同じものを聞く時に返す ETag（聞いた中身の印 → ETag） */
		public final Map<String, String> etags = new java.util.HashMap<>();
		/** 答えが前と同じだったものの数 */
		public int unchanged;
	}

	/**
	 * 訳を (キー, 原文のハッシュ) で引く（クエスト用）。送るのは名前空間・キー・ハッシュと言語だけで、文章は送らない。
	 *
	 * 前に同じものを聞いた時の ETag を渡すと、サーバーは答えが変わっていない分の本文を返さない（304）。
	 * その分は {@link Lookup#answered} に入らないので、手元の保存をそのまま使う。
	 *
	 * @param etags 前の {@link Lookup#etags}（無ければ空の表）
	 * @throws IOException サーバーにつながらない・断られた時（この時は「訳が無かった」とは扱わない）
	 */
	public Lookup lookup(String namespace, List<QuestFiller.Ask> asks, Map<String, String> etags)
			throws IOException, InterruptedException {
		// 同じものを聞く時は、いつも同じ順番・同じ分け方にする（聞いた中身の印が前と合うように）
		List<QuestFiller.Ask> sorted = new ArrayList<>(asks);
		sorted.sort(java.util.Comparator.comparing(QuestFiller.Ask::key));
		Lookup out = new Lookup();
		for (int from = 0; from < sorted.size(); from += MAX_LOOKUP_ITEMS) {
			List<QuestFiller.Ask> part = sorted.subList(from, Math.min(from + MAX_LOOKUP_ITEMS, sorted.size()));
			JsonArray items = new JsonArray();
			for (QuestFiller.Ask ask : part) {
				JsonObject item = new JsonObject();
				item.addProperty("ns", namespace);
				item.addProperty("key", ask.key());
				item.addProperty("h", ask.hash());
				items.add(item);
			}
			JsonObject body = new JsonObject();
			body.addProperty("locale", locale);
			body.add("items", items);
			String text = body.toString();
			String mark = Hashing.sourceHash(text);
			String known = etags.get(mark);
			HttpRequest.Builder builder = HttpRequest.newBuilder(URI.create(base + "/v1/lookup"))
					.timeout(Duration.ofSeconds(30)).header("User-Agent", userAgent)
					.header("Content-Type", "application/json");
			if (known != null) {
				builder.header("If-None-Match", known);
			}
			HttpRequest request = builder.POST(HttpRequest.BodyPublishers.ofString(text, StandardCharsets.UTF_8)).build();
			HttpResponse<InputStream> response = http.send(request, HttpResponse.BodyHandlers.ofInputStream());
			byte[] bytes = readLimited(response.body(), MAX_BUNDLE_BYTES);
			if (response.statusCode() == 304 && known != null) {  // 前と同じ答え
				out.unchanged += part.size();
				out.etags.put(mark, known);
				continue;
			}
			if (response.statusCode() != 200 || bytes == null) {
				throw new IOException("サーバーの答えが " + response.statusCode());
			}
			try {
				JsonElement root = JsonParser.parseReader(new InputStreamReader(new ByteArrayInputStream(bytes), StandardCharsets.UTF_8));
				if (root.isJsonObject() && root.getAsJsonObject().get("found") instanceof JsonArray found) {
					for (JsonElement e : found) {
						if (e instanceof JsonObject o && namespace.equals(text(o, "ns")) && text(o, "key") != null
								&& text(o, "h") != null && text(o, "t") != null) {
							out.found.put(text(o, "key"), new Bundle.Entry(text(o, "h"), text(o, "t")));
						}
					}
				}
			} catch (RuntimeException e) {
				throw new IOException("サーバーの答えが読めない", e);
			}
			out.answered.addAll(part);
			response.headers().firstValue("ETag").filter(tag -> !tag.isEmpty() && tag.length() <= 200)
					.ifPresent(tag -> out.etags.put(mark, tag));
		}
		return out;
	}

	private static String text(JsonObject o, String name) {
		JsonElement e = o.get(name);
		return e != null && e.isJsonPrimitive() && e.getAsJsonPrimitive().isString() ? e.getAsString() : null;
	}

	private static Map<String, String> parseStates(byte[] bytes) {
		Map<String, String> out = new java.util.HashMap<>();
		JsonElement root = JsonParser.parseReader(new InputStreamReader(new ByteArrayInputStream(bytes), StandardCharsets.UTF_8));
		if (root.isJsonObject() && root.getAsJsonObject().get("jars") instanceof JsonObject jars) {
			for (Map.Entry<String, JsonElement> e : jars.entrySet()) {
				if (e.getValue().isJsonPrimitive() && e.getValue().getAsJsonPrimitive().isString()) {
					out.put(e.getKey(), e.getValue().getAsString());
				}
			}
		}
		return out;
	}

	/** 上限まで読む。上限を越えたら null（残りは読まずに閉じる）。 */
	private static byte[] readLimited(InputStream in, int limit) throws IOException {
		try (in) {
			byte[] data = in.readNBytes(limit + 1);
			return data.length > limit ? null : data;
		}
	}
}
