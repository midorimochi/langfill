package midorimoti.langfill.core;

import java.io.IOException;
import java.io.Reader;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.Collection;
import java.util.HashMap;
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
 * <li>missed: サーバーに聞いて、訳が無かったもの（キー → 原文のハッシュ）</li>
 * <li>checkedAt: 全部をサーバーに確かめ直した時刻。{@link #RECHECK} たつと、訳があるものも無かったものも聞き直す
 *     （サーバーの訳は、後から増えたり直されたりする）</li>
 * <li>etags: 確かめ直しの時にサーバーへ返す ETag（聞いた中身の印 → ETag）。答えが前と同じなら、サーバーは本文を返さない</li>
 * </ul>
 * ゲームのメインのスレッド（読む）と裏のスレッド（足す・保存する）の両方から使う。
 */
public final class QuestCache {
	/** 全部を確かめ直すまでの時間（秒）。 */
	public static final long RECHECK = 24L * 3600;
	private static final Pattern HASH = Pattern.compile("[0-9a-f]{64}");
	private static final int MAX_ETAG = 200;

	private final Map<String, Bundle.Entry> found = new ConcurrentHashMap<>();
	private final Map<String, String> missed = new ConcurrentHashMap<>();
	private volatile Map<String, String> etags = Map.of();
	private volatile long checkedAt;

	/** その原文の訳。無ければ null。 */
	public String get(String key, String hash) {
		Bundle.Entry entry = found.get(key);
		return entry != null && entry.h().equals(hash) ? entry.t() : null;
	}

	/** その原文を前に聞いて、訳が無かったか。 */
	public boolean missed(String key, String hash) {
		return hash.equals(missed.get(key));
	}

	/** 全部を確かめ直してから、まだ {@link #RECHECK} たっていないか。 */
	public boolean fresh(long now) {
		return checkedAt > 0 && now - checkedAt < RECHECK;
	}

	public Map<String, String> etags() {
		return etags;
	}

	public int size() {
		return found.size();
	}

	/**
	 * サーバーが答えた分の結果を入れる（答えが前と同じだった分は、渡さない）。
	 *
	 * @param asked 聞いて、答えが返ってきたもの
	 * @param answers 返ってきた訳（キー → 原文のハッシュと訳）。聞いたものと原文のハッシュが合うものだけを使う
	 * @return 訳が変わった数（新しく入った・別の訳になった・無くなった）
	 */
	public int record(Collection<QuestFiller.Ask> asked, Map<String, Bundle.Entry> answers) {
		int changed = 0;
		for (QuestFiller.Ask ask : asked) {
			Bundle.Entry answer = answers.get(ask.key());
			if (answer != null && answer.h().equals(ask.hash()) && !answer.t().isEmpty() && answer.t().length() <= Bundle.MAX_TEXT) {
				if (!answer.equals(found.put(ask.key(), answer))) {
					changed++;
				}
				missed.remove(ask.key());
			} else {
				if (found.remove(ask.key()) != null) {  // サーバーが訳を下げた・原文が変わった
					changed++;
				}
				missed.put(ask.key(), ask.hash());
			}
		}
		return changed;
	}

	/** 全部を確かめ直した、と記録する。 */
	public void checked(long now, Map<String, String> etags) {
		this.etags = Map.copyOf(etags);
		this.checkedAt = now;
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
			Map<String, String> etags = new HashMap<>();
			if (root.get("etags") instanceof JsonObject t) {
				for (Map.Entry<String, JsonElement> e : t.entrySet()) {
					String etag = e.getValue().getAsString();
					if (HASH.matcher(e.getKey()).matches() && !etag.isEmpty() && etag.length() <= MAX_ETAG) {
						etags.put(e.getKey(), etag);
					}
				}
			}
			cache.etags = Map.copyOf(etags);
			// 前の版の保存には checkedAt が無い。0 のままにして、次に全部を確かめ直す
			cache.checkedAt = root.has("checkedAt") ? root.get("checkedAt").getAsLong() : 0;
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
		JsonObject t = new JsonObject();
		etags.forEach(t::addProperty);
		root.add("found", f);
		root.add("missed", m);
		root.add("etags", t);
		root.addProperty("checkedAt", checkedAt);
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
