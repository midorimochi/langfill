package midorimoti.langfill.core;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Objects;
import java.util.regex.Pattern;

/**
 * FTB Quests の翻訳の表に、訳を足す所の判断。
 *
 * FTB Quests は言語ごとに表（キー → 文、またはキー → 文のリスト）を持ち、今の言語の表にキーが無ければ英語の表を使う。
 * ここでは「今の言語の表に足すもの」と「サーバーに聞くもの」を決める。表そのものには触らない。
 *
 * <ul>
 * <li>足すのは、今の言語の表にキーが無いか、値が英語と同じ時だけ（遊ぶ先のサーバーが持っている訳は上書きしない）</li>
 * <li>原文のハッシュは、いつも en_us の表の値から取る</li>
 * <li>リストは要素ごとに訳を当てる。長さと順番は変えない。訳が無い要素は英語のまま</li>
 * </ul>
 */
public final class QuestFiller {
	/** サーバーでの、クエストの文の名前空間。 */
	public static final String NAMESPACE = "ftbquests";
	/** 英字が 2 文字続く所が無い値は、訳さない（サーバーも原文として扱わない）。 */
	private static final Pattern HAS_LETTERS = Pattern.compile("[A-Za-z]{2}");

	private QuestFiller() {
	}

	/** サーバーに聞く 1 件。key はリストの要素なら「元のキー#番号」。 */
	public record Ask(String key, String hash) {
	}

	/** 判断の結果。 */
	public static final class Plan {
		/** 今の言語の表に入れるもの（キー → String か List&lt;String&gt;） */
		public final Map<String, Object> additions = new LinkedHashMap<>();
		/** サーバーに聞ける全部（訳を持っているものも入る。確かめ直す時に聞く） */
		public final List<Ask> all = new ArrayList<>();
		/** まだ一度も聞いていないもの（訳を持っておらず、「無かった」の記録も無い） */
		public final List<Ask> unknown = new ArrayList<>();
		/** 訳を当てた文の数（リストは要素ごとに数える） */
		public int applied;
		/** もう訳されていたので、そのままにしたキーの数 */
		public int kept;
	}

	/**
	 * @param english en_us の表（キー → String か List&lt;String&gt;）
	 * @param target 今の言語の表（無ければ空の表）
	 */
	public static Plan plan(Map<String, Object> english, Map<String, Object> target, QuestCache cache) {
		Plan plan = new Plan();
		for (Map.Entry<String, Object> e : english.entrySet()) {
			String key = e.getKey();
			Object source = e.getValue();
			Object current = target.get(key);
			if (current != null && !Objects.equals(current, source)) {
				plan.kept++;
				continue;
			}
			if (source instanceof String text) {
				String translated = find(plan, cache, key, text);
				if (translated != null) {
					plan.additions.put(key, translated);
					plan.applied++;
				}
			} else if (source instanceof List<?> list) {
				List<String> out = new ArrayList<>(list.size());
				boolean any = false;
				for (int i = 0; i < list.size(); i++) {
					String text = String.valueOf(list.get(i));
					String translated = find(plan, cache, key + "#" + i, text);
					if (translated != null) {
						any = true;
						plan.applied++;
					}
					out.add(translated != null ? translated : text);
				}
				if (any) {
					plan.additions.put(key, out);
				}
			}
		}
		return plan;
	}

	private static String find(Plan plan, QuestCache cache, String key, String text) {
		if (!HAS_LETTERS.matcher(text).find()) {
			return null;
		}
		Ask ask = new Ask(key, Hashing.sourceHash(text));
		plan.all.add(ask);
		String translated = cache.get(key, ask.hash());
		if (translated == null && !cache.missed(key, ask.hash())) {
			plan.unknown.add(ask);
		}
		return translated;
	}
}
