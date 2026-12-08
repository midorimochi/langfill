package midorimoti.langfill.core;

import java.io.IOException;
import java.io.Reader;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.Collection;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.regex.Pattern;

import com.google.gson.JsonElement;
import com.google.gson.JsonObject;
import com.google.gson.JsonParser;

/**
 * クエストの訳の、手元の保存（langfill/quests-&lt;言語&gt;.json）。
 *
 * <ul>
 * <li>found: サーバーから取った訳（キー → 原文のハッシュと訳）</li>
 * <li>missed: サーバーに聞いて、訳が無かったもの（キー → 原文のハッシュ）。しばらくは聞き直さない</li>
 * </ul>
 * ゲームのメインのスレッド（読む）と裏のスレッド（足す・保存する）の両方から使う。
 */
public final class QuestCache {
	/** 訳が無かったものを聞き直すまでの時間（秒）。 */
	public static final long RECHECK_MISSED = 24L * 3600;
	private static final Pattern HASH = Pattern.compile("[0-9a-f]{64}");

	private final Map<String, Bundle.Entry> found = new ConcurrentHashMap<>();
	private final Map<String, String> missed = new ConcurrentHashMap<>();
	private volatile long missedAt;

	/** その原文の訳。無ければ null。 */
	public String get(String key, String hash) {
		Bundle.Entry entry = found.get(key);
		return entry != null && entry.h().equals(hash) ? entry.t() : null;
	}

	/** その原文を少し前に聞いて、訳が無かったか。 */
	public boolean missedRecently(String key, String hash, long now) {
		return now - missedAt < RECHECK_MISSED && hash.equals(missed.get(key));
	}

	public int size() {
		return found.size();
	}

	/**
	 * サーバーに聞いた結果を入れる。
	 *
	 * @param asked 聞いたもの
	 * @param answers 返ってきた訳（キー → 原文のハッシュと訳）。聞いたものと原文のハッシュが合うものだけを使う
	 * @return 新しく入った訳の数
	 */
	public int record(Collection<QuestFiller.Ask> asked, Map<String, Bundle.Entry> answers, long now) {
		if (now - missedAt >= RECHECK_MISSED) {
			missed.clear();  // 古い「無かった」の記録は、まとめて捨てて聞き直す
		}
		int added = 0;
		for (QuestFiller.Ask ask : asked) {
			Bundle.Entry answer = answers.get(ask.key());
			if (answer != null && answer.h().equals(ask.hash()) && !answer.t().isEmpty() && answer.t().length() <= Bundle.MAX_TEXT) {
				found.put(ask.key(), answer);
				missed.remove(ask.key());
				added++;
			} else {
				missed.put(ask.key(), ask.hash());
			}
		}
		missedAt = now;
		return added;
	}

	public static QuestCache load(Path file) {
		QuestCache cache = new QuestCache();
		if (!Files.isRegularFile(file)) {
			return cache;
		}
		try (Reader reader = Files.newBufferedReader(file, StandardCharsets.UTF_8)) {
			JsonObject root = JsonParser.parseReader(reader).getAsJsonObject();
			if (root.get("found") instanceof JsonObject f) {
				for (Map.Entry<String, JsonElement> e : f.entrySet()) {
					if (e.getValue() instanceof JsonObject o && o.has("h") && o.has("t")) {
						String h = o.get("h").getAsString();
						String t = o.get("t").getAsString();
						if (HASH.matcher(h).matches() && !t.isEmpty() && t.length() <= Bundle.MAX_TEXT) {
							cache.found.put(e.getKey(), new Bundle.Entry(h, t));
						}
					}
				}
			}
			if (root.get("missed") instanceof JsonObject m) {
				for (Map.Entry<String, JsonElement> e : m.entrySet()) {
					String h = e.getValue().getAsString();
					if (HASH.matcher(h).matches()) {
						cache.missed.put(e.getKey(), h);
					}
				}
			}
			cache.missedAt = root.has("missedAt") ? root.get("missedAt").getAsLong() : 0;
		} catch (IOException | RuntimeException e) {
			return new QuestCache();  // 壊れていたら、無い物として作り直す
		}
		return cache;
	}

	public void save(Path file) {
		JsonObject root = new JsonObject();
		JsonObject f = new JsonObject();
		found.forEach((key, entry) -> {
			JsonObject o = new JsonObject();
			o.addProperty("h", entry.h());
			o.addProperty("t", entry.t());
			f.add(key, o);
		});
		JsonObject m = new JsonObject();
		missed.forEach(m::addProperty);
		root.add("found", f);
		root.add("missed", m);
		root.addProperty("missedAt", missedAt);
		try {
			Files.createDirectories(file.getParent());
			Path tmp = file.resolveSibling(file.getFileName() + ".tmp");
			try (Writer writer = Files.newBufferedWriter(tmp, StandardCharsets.UTF_8)) {
				writer.write(root.toString());
			}
			Files.move(tmp, file, StandardCopyOption.REPLACE_EXISTING);
		} catch (IOException e) {
			// 保存できなくても動きは変わらない（次にもう一度聞くだけ）
		}
	}
}
