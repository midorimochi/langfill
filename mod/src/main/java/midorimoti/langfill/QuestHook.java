package midorimoti.langfill;

import java.lang.ref.WeakReference;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.concurrent.atomic.AtomicBoolean;

import midorimoti.langfill.core.QuestCache;
import midorimoti.langfill.core.QuestFiller;
import net.minecraft.client.Minecraft;
import net.minecraft.nbt.CompoundTag;
import net.minecraft.nbt.ListTag;
import net.minecraft.nbt.StringTag;
import net.minecraft.nbt.Tag;

/**
 * FTB Quests のクエストの文に訳を当てる。FTB Quests に触るのは、このクラスと {@code mixin.ftbquests} の mixin だけ。
 *
 * FTB Quests のクライアントは、遊ぶ先のサーバー（シングルプレイなら中のサーバー）から言語ごとの翻訳の表を受け取る。
 * 今の言語の表にキーが無ければ、英語の表を使う。ここでは、表を受け取った直後に、今の言語の表に訳を足す。
 *
 * <ul>
 * <li>FTB Quests はビルドの時に要らないように、公開されているメソッドをリフレクションで呼ぶ。
 *     版が違ってメソッドが見つからない時は、何もしない（ログに 1 回出す）</li>
 * <li>受け取った表は書き換えない。シングルプレイでは、中のサーバーの表と同じ物が届くので、書き換えると
 *     訳がパックの lang に保存されてしまう。足す時は新しい表を作って、クライアントの側だけ差し替える</li>
 * <li>ここ（ゲームのメインのスレッド）では通信も保存もしない。訳を持っていない文は、裏のスレッドでサーバーに聞く</li>
 * </ul>
 */
public final class QuestHook {
	private static final String ENGLISH = "en_us";
	private static final AtomicBoolean ASKING = new AtomicBoolean();
	private static boolean broken;
	private static WeakReference<Object> lastManager = new WeakReference<>(null);
	private static WeakReference<Map<String, Object>> lastTables = new WeakReference<>(null);
	/** 最後に差し替えた表と、その時に遊ぶ先のサーバーから届いていた表（無ければ null）。当て直す時は、届いていた表から作り直す */
	private static WeakReference<Object> ourTable = new WeakReference<>(null);
	private static Object serverTable;

	private QuestHook() {
	}

	/**
	 * FTB Quests が翻訳の表を受け取った直後に呼ばれる（{@code TranslationManagerMixin}）。
	 *
	 * @param manager クライアントの TranslationManager
	 * @param tables その中の、言語 → 表
	 */
	public static void onTableSynced(Object manager, Map<String, Object> tables) {
		if (broken || !Config.quests()) {  // 設定がオフの時は、FTB Quests のクラスにも触らない
			return;
		}
		try {
			lastManager = new WeakReference<>(manager);
			lastTables = new WeakReference<>(tables);
			apply(manager, tables, true);
		} catch (Throwable t) {  // FTB Quests の版が違う時など。クエストの画面は止めない
			broken = true;
			LangFill.LOGGER.error("LangFill: クエストに訳を当てられない（これ以降は何もしない）", t);
		}
	}

	private static void apply(Object manager, Map<String, Object> tables, boolean mayAsk) throws ReflectiveOperationException {
		Object file = Ftb.clientFile();
		if (file == null) {
			return;
		}
		String locale = (String) Ftb.GET_LOCALE.invoke(file);
		LangFill.Session session = LangFill.questSession(locale);
		Object english = tables.get(ENGLISH);
		if (session == null || english == null || ENGLISH.equals(locale)) {
			return;
		}
		QuestCache cache = session.quests();
		if (cache == null) {  // 手元の保存をまだ読んでいる。読めたら当て直す
			session.whenQuestsReady(() -> Minecraft.getInstance().execute(() -> reapply(manager)));
			return;
		}
		long t0 = System.nanoTime();
		Object current = tables.get(locale);
		if (current != null && current == ourTable.get()) {
			// 前に差し替えた表がそのまま残っている。足した訳を「遊ぶ先のサーバーの訳」と見ないように、届いていた表から作り直す
			// （こうしないと、サーバーの訳が直された時に、前の訳が残る）
			current = serverTable;
		} else {
			serverTable = current;
		}
		Map<String, Object> target = current == null ? Map.of() : entries(current);
		QuestFiller.Plan plan = QuestFiller.plan(entries(english), target, cache);
		if (!plan.additions.isEmpty() || current != tables.get(locale)) {
			// 受け取った表は書き換えず、新しい表に写してから足す
			Object fresh = Ftb.NEW_TABLE.newInstance();
			Map<String, Object> all = new HashMap<>(target);
			all.putAll(plan.additions);
			for (Map.Entry<String, Object> e : all.entrySet()) {
				if (e.getValue() instanceof String text) {
					Ftb.PUT_STRING.invoke(fresh, e.getKey(), text);
				} else {
					Ftb.PUT_LIST.invoke(fresh, e.getKey(), e.getValue());
				}
			}
			tables.put(locale, fresh);
			ourTable = new WeakReference<>(fresh);
		}
		// 全部を確かめ直してから時間がたっていたら、訳を持っているものも聞き直す（サーバーの訳が増えた・直された分を取る）
		boolean recheck = !cache.fresh(System.currentTimeMillis() / 1000);
		List<QuestFiller.Ask> asks = new ArrayList<>(recheck ? plan.all : plan.unknown);
		LangFill.LOGGER.info("LangFill: クエスト: 当てた {}、訳がもうある {}、サーバーに聞く {}{}（{}、{} ms）", plan.applied, plan.kept,
				asks.size(), recheck ? "（全部を確かめ直す）" : "", locale, (System.nanoTime() - t0) / 1_000_000);
		if (mayAsk && !asks.isEmpty() && ASKING.compareAndSet(false, true)) {
			session.askQuests(asks, recheck, changed -> {
				ASKING.set(false);
				if (changed > 0) {
					Minecraft.getInstance().execute(() -> reapply(manager));
				}
			});
		}
	}

	/**
	 * 画面の「更新を確認」から呼ばれる。クエストの表がもう届いていれば（ワールドの中にいれば）、今すぐサーバーに聞き直す。
	 * 届いていなければ何もしない（次に表が届いた時に聞く）。
	 */
	static void refresh() {
		Object manager = lastManager.get();
		Map<String, Object> tables = lastTables.get();
		if (broken || manager == null || tables == null || !Config.quests()) {
			return;
		}
		try {
			Object file = Ftb.clientFile();
			if (file != null && Ftb.GET_MANAGER.invoke(file) == manager) {
				apply(manager, tables, true);
			}
		} catch (Throwable t) {
			broken = true;
			LangFill.LOGGER.error("LangFill: クエストに訳を当てられない（これ以降は何もしない）", t);
		}
	}

	/**
	 * 画面で FTB Quests の切り替えを変えた時に呼ばれる。この版では何もしない: 切り替えは、次にクエストの表が届いた時
	 * （ワールドに入り直した時）から効く。
	 */
	static void settingChanged() {
	}

	/** 訳が増えた後に、当て直して画面を作り直す。受け取った時と同じクエストのファイルがまだ生きている時だけ。 */
	private static void reapply(Object manager) {
		if (broken) {
			return;
		}
		try {
			Object file = Ftb.clientFile();
			Map<String, Object> tables = lastTables.get();
			if (file == null || tables == null || lastManager.get() != manager || Ftb.GET_MANAGER.invoke(file) != manager) {
				return;
			}
			apply(manager, tables, false);
			Ftb.CLEAR_CACHE.invoke(file);
			Ftb.REFRESH_GUI.invoke(file);
		} catch (Throwable t) {
			broken = true;
			LangFill.LOGGER.error("LangFill: クエストに訳を当てられない（これ以降は何もしない）", t);
		}
	}

	/** 表の中身（キー → String か List&lt;String&gt;）。表が公開している NBT への書き出しを通して読む。 */
	private static Map<String, Object> entries(Object table) throws ReflectiveOperationException {
		CompoundTag tag = (CompoundTag) Ftb.SAVE_TO_NBT.invoke(table);
		Map<String, Object> out = new HashMap<>(tag.size() * 2);
		for (String key : tag.getAllKeys()) {
			Tag value = tag.get(key);
			if (value instanceof StringTag text) {
				out.put(key, text.getAsString());
			} else if (value instanceof ListTag list) {
				List<String> items = new ArrayList<>(list.size());
				for (Tag item : list) {
					items.add(item.getAsString());
				}
				out.put(key, items);
			}
		}
		return out;
	}

	/** FTB Quests のクラスとメソッド（最初に使う時に探す。見つからなければ例外で、呼んだ側が止める）。 */
	private static final class Ftb {
		static final Class<?> FILE;
		static final Method GET_LOCALE;
		static final Method GET_MANAGER;
		static final Method CLEAR_CACHE;
		static final Method REFRESH_GUI;
		static final java.lang.reflect.Constructor<?> NEW_TABLE;
		static final Method PUT_STRING;
		static final Method PUT_LIST;
		static final Method SAVE_TO_NBT;

		static {
			try {
				FILE = Class.forName("dev.ftb.mods.ftbquests.client.ClientQuestFile");
				GET_LOCALE = FILE.getMethod("getLocale");
				GET_MANAGER = FILE.getMethod("getTranslationManager");
				CLEAR_CACHE = FILE.getMethod("clearCachedData");
				REFRESH_GUI = FILE.getMethod("refreshGui");
				Class<?> table = Class.forName("dev.ftb.mods.ftbquests.quest.translation.TranslationTable");
				NEW_TABLE = table.getConstructor();
				PUT_STRING = table.getMethod("put", String.class, String.class);
				PUT_LIST = table.getMethod("put", String.class, List.class);
				SAVE_TO_NBT = table.getMethod("saveToNBT");
			} catch (ReflectiveOperationException e) {
				throw new ExceptionInInitializerError(e);
			}
		}

		static Object clientFile() throws ReflectiveOperationException {
			return FILE.getField("INSTANCE").get(null);
		}
	}
}
