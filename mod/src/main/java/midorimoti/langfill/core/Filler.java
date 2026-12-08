package midorimoti.langfill.core;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * ゲームの言語の表（キー → 表示する文）に、束の訳を当てる。
 *
 * 当てるのは次の 2 つがそろった時だけ:
 * <ol>
 * <li>手元の en_us の値（書き換える前）のハッシュが、訳に付いている原文のハッシュと同じ
 *     （リソースパックや KubeJS で英語が変えられていたら当てない）</li>
 * <li>表の今の値が、その英語のまま（MOD 自身の ja_jp や、使う人のリソースパックが訳していたら上書きしない）</li>
 * </ol>
 */
public final class Filler {
	private Filler() {
	}

	/** 当てた結果の数え上げ。 */
	public static final class Stats {
		/** 訳を当てた数 */
		public int applied;
		/** もう訳されていたので、そのままにした数 */
		public int kept;
		/** 手元の英語が、訳の元になった英語と違っていた数 */
		public int changedSource;
		/** 手元の en_us にそのキーが無かった数 */
		public int noSource;
		/** changedSource の見本（名前空間:キー）。ログ用 */
		public final List<String> changedSample = new ArrayList<>();

		@Override
		public String toString() {
			return "当てた " + applied + "、訳がもうある " + kept + "、英語が違う " + changedSource + "、英語が無い " + noSource;
		}
	}

	/**
	 * @param table ゲームの言語の表（書き換える）
	 * @param rawEnglish 名前空間 → キー → en_us の値（書き換える前）
	 * @param skip 当てない名前空間
	 */
	public static Stats fill(Map<String, String> table, Map<String, Map<String, String>> rawEnglish, Index index,
			Set<String> skip) {
		Stats stats = new Stats();
		for (String ns : index.namespaces()) {
			if (skip.contains(ns)) {
				continue;
			}
			Map<String, String> english = rawEnglish.getOrDefault(ns, Map.of());
			for (Map.Entry<String, List<Bundle.Entry>> e : index.keys(ns).entrySet()) {
				String key = e.getKey();
				String raw = english.get(key);
				if (raw == null) {
					stats.noSource++;
					continue;
				}
				String hash = Hashing.sourceHash(raw);
				Bundle.Entry match = null;
				for (Bundle.Entry candidate : e.getValue()) {
					if (candidate.h().equals(hash)) {
						match = candidate;
						break;
					}
				}
				if (match == null) {
					stats.changedSource++;
					if (stats.changedSample.size() < 5) {
						stats.changedSample.add(ns + ":" + key);
					}
					continue;
				}
				String current = table.get(key);
				if (current == null || current.equals(RawLang.asLoaded(raw))) {
					// 訳にも、ゲームが ja_jp のファイルにかけるのと同じ書き換えをかける
					table.put(key, RawLang.asLoaded(match.t()));
					stats.applied++;
				} else {
					stats.kept++;
				}
			}
		}
		return stats;
	}
}
