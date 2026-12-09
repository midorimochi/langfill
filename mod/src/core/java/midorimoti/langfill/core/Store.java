package midorimoti.langfill.core;

import java.io.IOException;
import java.io.Reader;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.nio.file.attribute.BasicFileAttributes;
import java.util.Collection;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;

import com.google.gson.Gson;
import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

/**
 * 手元の保存（ゲームのフォルダーの langfill/）。
 *
 * <pre>
 * langfill/jars.json                     jar のパス → 大きさ・更新時刻・SHA-1（SHA-1 を毎回計算しないため。このPCの外には出さない）
 * langfill/bundles/&lt;言語&gt;/&lt;SHA-1&gt;.json   サーバーから取った束
 * langfill/state-&lt;言語&gt;.json            jar ごとの、最後に確かめた時刻・ETag・状態
 * </pre>
 *
 * ファイル名に使うのは、決まった言語の名前と、自分で計算した SHA-1 だけ（サーバーが言ってきた名前は使わない）。
 */
public final class Store {
	private static final Pattern LOCALE = Pattern.compile("[a-z]{2,3}_[a-z]{2,3}");
	private static final Pattern SHA1 = Pattern.compile("[0-9a-f]{40}");
	private static final Gson GSON = new Gson();

	private final Path root;

	public Store(Path root) {
		this.root = root;
	}

	/** jar ごとの、サーバーに確かめた記録。 */
	public static final class Check {
		/** 最後に確かめた時刻（エポックからの秒） */
		public long checked;
		public String etag;
		/** ok・partial・queued・unavailable・failed・refused・unknown */
		public String status;
		/** 最後に訳を頼んだ時刻（エポックからの秒。頼んだことが無ければ 0） */
		public long asked;
	}

	private Path bundleFile(String locale, String sha1) {
		if (!LOCALE.matcher(locale).matches() || !SHA1.matcher(sha1).matches()) {
			throw new IllegalArgumentException("言語か SHA-1 の形が違う");
		}
		return root.resolve("bundles").resolve(locale).resolve(sha1 + ".json");
	}

	/** 保存してある束。無い・壊れている時は null。 */
	public Bundle readBundle(String locale, String sha1) {
		Path file = bundleFile(locale, sha1);
		if (!Files.isRegularFile(file)) {
			return null;
		}
		try (Reader reader = Files.newBufferedReader(file, StandardCharsets.UTF_8)) {
			return Bundle.parse(reader, locale, sha1);
		} catch (IOException | RuntimeException e) {
			return null;
		}
	}

	/** 束を保存する（別の名前で書いてから置き換える。途中で止まっても、壊れた束が残らない）。 */
	public void writeBundle(String locale, String sha1, byte[] body) throws IOException {
		Path file = bundleFile(locale, sha1);
		Files.createDirectories(file.getParent());
		Path tmp = file.resolveSibling(sha1 + ".tmp");
		Files.write(tmp, body);
		Files.move(tmp, file, StandardCopyOption.REPLACE_EXISTING);
	}

	/** 入っている jar の束を全部読む（jar の SHA-1 → 束。束が無い jar は入らない）。 */
	public Map<String, Bundle> loadBundles(String locale, Collection<String> sha1s) {
		Map<String, Bundle> bundles = new LinkedHashMap<>();
		for (String sha1 : sha1s) {
			Bundle bundle = readBundle(locale, sha1);
			if (bundle != null) {
				bundles.put(sha1, bundle);
			}
		}
		return bundles;
	}

	/** 入っている jar の束を全部読んで、1 つにまとめる。 */
	public Index loadIndex(String locale, Collection<String> sha1s) {
		return Index.of(loadBundles(locale, sha1s).values());
	}

	/**
	 * jar ごとの SHA-1。大きさと更新時刻が前と同じ jar は、前に計算した値を使う。
	 * 読めなかった jar は、答えに入れない。
	 */
	public Map<Path, String> jarHashes(List<Path> jars) {
		Path file = root.resolve("jars.json");
		JsonObject old = readObject(file);
		JsonObject fresh = new JsonObject();
		Map<Path, String> out = new LinkedHashMap<>();
		for (Path jar : jars) {
			try {
				BasicFileAttributes attrs = Files.readAttributes(jar, BasicFileAttributes.class);
				long size = attrs.size();
				long mtime = attrs.lastModifiedTime().toMillis();
				String key = jar.toString();
				String sha1 = null;
				JsonElement before = old.get(key);
				if (before != null && before.isJsonObject()) {
					JsonObject b = before.getAsJsonObject();
					if (num(b, "size") == size && num(b, "mtime") == mtime && b.has("sha1")
							&& SHA1.matcher(b.get("sha1").getAsString()).matches()) {
						sha1 = b.get("sha1").getAsString();
					}
				}
				if (sha1 == null) {
					sha1 = Hashing.sha1(jar);
				}
				JsonObject entry = new JsonObject();
				entry.addProperty("size", size);
				entry.addProperty("mtime", mtime);
				entry.addProperty("sha1", sha1);
				fresh.add(key, entry);
				out.put(jar, sha1);
			} catch (IOException | RuntimeException e) {
				// 読めない jar は飛ばす
			}
		}
		writeObject(file, fresh);
		return out;
	}

	public Map<String, Check> loadState(String locale) {
		Map<String, Check> out = new LinkedHashMap<>();
		for (Map.Entry<String, JsonElement> e : readObject(stateFile(locale)).entrySet()) {
			if (!SHA1.matcher(e.getKey()).matches() || !e.getValue().isJsonObject()) {
				continue;
			}
			try {
				Check check = GSON.fromJson(e.getValue(), Check.class);
				if (check != null) {
					out.put(e.getKey(), check);
				}
			} catch (RuntimeException ex) {
				// 形が違う記録は捨てる（次に確かめ直すだけ）
			}
		}
		return out;
	}

	public void saveState(String locale, Map<String, Check> state) {
		writeObject(stateFile(locale), GSON.toJsonTree(state).getAsJsonObject());
	}

	/** クエストの訳の保存先。 */
	public Path questCacheFile(String locale) {
		if (!LOCALE.matcher(locale).matches()) {
			throw new IllegalArgumentException("言語の形が違う");
		}
		return root.resolve("quests-" + locale + ".json");
	}

	private Path stateFile(String locale) {
		if (!LOCALE.matcher(locale).matches()) {
			throw new IllegalArgumentException("言語の形が違う");
		}
		return root.resolve("state-" + locale + ".json");
	}

	private static long num(JsonObject o, String name) {
		JsonElement e = o.get(name);
		return e != null && e.isJsonPrimitive() && e.getAsJsonPrimitive().isNumber() ? e.getAsLong() : -1;
	}

	private static JsonObject readObject(Path file) {
		if (Files.isRegularFile(file)) {
			try (Reader reader = Files.newBufferedReader(file, StandardCharsets.UTF_8)) {
				JsonElement e = JsonParser.parseReader(reader);
				if (e.isJsonObject()) {
					return e.getAsJsonObject();
				}
			} catch (IOException | RuntimeException e) {
				// 壊れていたら、無い物として作り直す
			}
		}
		return new JsonObject();
	}

	private static void writeObject(Path file, JsonObject object) {
		try {
			Files.createDirectories(file.getParent());
			Path tmp = file.resolveSibling(file.getFileName() + ".tmp");
			try (Writer writer = Files.newBufferedWriter(tmp, StandardCharsets.UTF_8)) {
				GSON.toJson(object, writer);
			}
			Files.move(tmp, file, StandardCopyOption.REPLACE_EXISTING);
		} catch (IOException e) {
			// 保存できなくても動きは変わらない（次の起動でもう一度計算・確認するだけ）
		}
	}
}
