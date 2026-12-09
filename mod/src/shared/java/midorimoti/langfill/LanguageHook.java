package midorimoti.langfill;

import java.io.Reader;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

import midorimoti.langfill.core.Filler;
import midorimoti.langfill.core.Index;
import midorimoti.langfill.core.RawLang;
import net.minecraft.resources.ResourceLocation;
import net.minecraft.server.packs.resources.Resource;
import net.minecraft.server.packs.resources.ResourceManager;

/**
 * ゲームが言語の表を作り終える直前に呼ばれる（{@code ClientLanguageMixin}）。
 * 表にはもう、en_us と今の言語の lang が全部のリソースパックの分まで入っている。
 */
public final class LanguageHook {
	/** 束の用意を待つ長さ（ミリ秒）。ここはゲームのメインのスレッドなので、長くは待たない。 */
	private static final long WAIT_MILLIS = 2000;

	private LanguageHook() {
	}

	public static void fill(Map<String, String> table, ResourceManager resources, List<String> languages) {
		try {
			if (languages.isEmpty()) {
				return;
			}
			String locale = languages.get(languages.size() - 1);
			LangFill.Session session = LangFill.session(locale);
			if (session == null) {
				return;
			}
			Index index = session.index(WAIT_MILLIS);
			if (index == null) {
				LangFill.LOGGER.info("LangFill: 束の用意がまだなので、後で言語を読み込み直す");
				return;
			}
			if (index.isEmpty()) {
				session.applied(0);
				return;
			}
			long t0 = System.nanoTime();
			Set<String> skip = Config.disabledNamespaces();
			Set<String> present = resources.getNamespaces();
			Map<String, Map<String, String>> english = new HashMap<>();
			for (String ns : index.namespaces()) {
				if (skip.contains(ns) || !present.contains(ns)) {
					continue;
				}
				ResourceLocation file = ResourceLocation.tryBuild(ns, "lang/en_us.json");
				if (file == null) {
					continue;
				}
				// 下のパックから順に読んで、上のパックの値で上書きする（ゲームと同じ順）
				Map<String, String> values = new HashMap<>();
				for (Resource resource : resources.getResourceStack(file)) {
					try (Reader reader = resource.openAsReader()) {
						values.putAll(RawLang.parse(reader));
					} catch (Exception e) {
						LangFill.LOGGER.warn("LangFill: {} の en_us を読めなかった（{}）", ns, e.toString());
					}
				}
				english.put(ns, values);
			}
			Filler.Stats stats = Filler.fill(table, english, index, skip);
			session.applied(stats.applied);
			LangFill.LOGGER.info("LangFill: {}（{}、{} ms、スレッド {}）", stats, locale, (System.nanoTime() - t0) / 1_000_000,
					Thread.currentThread().getName());
			if (!stats.changedSample.isEmpty()) {
				LangFill.LOGGER.info("LangFill: 英語が違ったキーの例: {}", stats.changedSample);
			}
			String debug = System.getProperty("langfill.debugKeys");
			if (debug != null) {
				for (String key : debug.split(",")) {
					LangFill.LOGGER.info("LangFill: [debug] {} = {}", key, table.get(key));
				}
			}
		} catch (Throwable t) {  // 訳を当てられなくても、言語の読み込みは止めない
			LangFill.LOGGER.error("LangFill: 訳を当てる所で失敗した", t);
		}
	}
}
