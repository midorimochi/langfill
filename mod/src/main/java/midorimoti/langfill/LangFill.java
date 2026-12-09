package midorimoti.langfill;

import java.io.Reader;
import java.net.URI;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.function.IntConsumer;

import com.mojang.blaze3d.platform.InputConstants;
import com.mojang.logging.LogUtils;
import midorimoti.langfill.core.Bundle;
import midorimoti.langfill.core.Fetcher;
import midorimoti.langfill.core.Index;
import midorimoti.langfill.core.ModStatus;
import midorimoti.langfill.core.QuestCache;
import midorimoti.langfill.core.QuestFiller;
import midorimoti.langfill.core.RawLang;
import midorimoti.langfill.core.Store;
import net.minecraft.client.KeyMapping;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.components.toasts.SystemToast;
import net.minecraft.client.gui.screens.TitleScreen;
import net.minecraft.client.resources.language.LanguageInfo;
import net.minecraft.network.chat.Component;
import net.minecraft.resources.ResourceLocation;
import net.neoforged.api.distmarker.Dist;
import net.neoforged.bus.api.IEventBus;
import net.neoforged.fml.ModContainer;
import net.neoforged.fml.ModList;
import net.neoforged.fml.common.Mod;
import net.neoforged.fml.config.ModConfig;
import net.neoforged.fml.loading.FMLPaths;
import net.neoforged.neoforge.client.event.ClientTickEvent;
import net.neoforged.neoforge.client.event.RegisterKeyMappingsEvent;
import net.neoforged.neoforge.client.gui.IConfigScreenFactory;
import net.neoforged.neoforge.client.settings.KeyConflictContext;
import net.neoforged.neoforge.common.NeoForge;
import org.slf4j.Logger;

/**
 * LangFill: ほかの MOD の日本語が無い所を、翻訳サーバーから取ってきた訳で埋める（クライアントだけで動く）。
 *
 * 流れ:
 * <ol>
 * <li>起動の時に、裏のスレッドで、入っている jar の SHA-1 を計算して、手元に保存してある束を読む</li>
 * <li>ゲームが言語を読み込む時に、束の訳を言語の表に当てる（{@link LanguageHook}）。ここでは通信もディスクの書き込みもしない</li>
 * <li>裏のスレッドで、サーバーに束を確かめに行く。束が増えたら保存して、言語だけを読み込み直す</li>
 * </ol>
 *
 * 画面は {@link StatusScreen}（状態と設定。MOD の一覧の設定ボタンか、キー割り当てで開く）と
 * {@link AboutScreen}（説明。最初の起動の時に 1 回だけ、タイトル画面の前に出す）。
 */
@Mod(value = LangFill.MOD_ID, dist = Dist.CLIENT)
public final class LangFill {
	public static final String MOD_ID = "langfill";
	static final Logger LOGGER = LogUtils.getLogger();
	/** サーバーが訳を持っている言語。これ以外の言語では何もしない（サーバーにもつながない）。 */
	static final Set<String> LOCALES = Set.of("ja_jp");
	/** 画面を開くキー（既定では割り当てない） */
	private static final KeyMapping OPEN_KEY = new KeyMapping("key.langfill.open", KeyConflictContext.IN_GAME,
			InputConstants.UNKNOWN, "key.categories.langfill");
	private static final SystemToast.SystemToastId TOAST = new SystemToast.SystemToastId();

	private static final ExecutorService WORKER = Executors.newSingleThreadExecutor(r -> {
		Thread thread = new Thread(r, "LangFill");
		thread.setDaemon(true);
		return thread;
	});
	/** 画面に出す中身が変わるたびに増える番号 */
	private static final AtomicInteger REVISION = new AtomicInteger();
	private static volatile Session session;
	private static volatile boolean reloadWanted;
	/** 説明の画面は、もう出さなくてよい（見せた・前の起動で見せてあった） */
	private static boolean noticeDone;
	/** 前の起動までに、説明の画面を見せてあるか（印のファイル。最初に要る時に 1 回だけ調べる） */
	private static Boolean noticeSeen;
	/** この起動で、言語の切り替えを勧めるかを調べた */
	private static boolean offerChecked;
	/** この起動で、「動き始めた」の通知を出した */
	private static boolean startToastShown;
	private static String version = "dev";

	public LangFill(IEventBus modBus, ModContainer container) {
		container.registerConfig(ModConfig.Type.STARTUP, Config.SPEC);
		version = container.getModInfo().getVersion().toString();
		// 画面とキーは、設定で切ってある時も登録する（切った後に、画面から戻せるように）
		container.registerExtensionPoint(IConfigScreenFactory.class, (mod, parent) -> new StatusScreen(parent));
		modBus.addListener((RegisterKeyMappingsEvent event) -> event.register(OPEN_KEY));
		NeoForge.EVENT_BUS.addListener(LangFill::onClientTick);
		if (!Config.enabled()) {
			LOGGER.info("LangFill: 設定で切ってある");
			return;
		}
		session(Minecraft.getInstance().options.languageCode);
	}

	/** その言語の用意（束の読み込みと取得）。まだなら始める。対応していない言語・切ってある時は null。 */
	static synchronized Session session(String locale) {
		if (!Config.enabled() || !LOCALES.contains(locale)) {
			return null;
		}
		Session current = session;
		if (current == null || !current.locale.equals(locale)) {
			current = new Session(locale);
			session = current;
			WORKER.execute(current::run);
		}
		return current;
	}

	/** クエストの訳を使う時の用意。設定で切ってある時・対応していない言語の時は null。 */
	static Session questSession(String locale) {
		return Config.quests() ? session(locale) : null;
	}

	/** 次に画面が空いた時に、言語だけを読み込み直す。 */
	static void requestReload() {
		reloadWanted = true;
	}

	static int revision() {
		return REVISION.get();
	}

	static void changed() {
		REVISION.incrementAndGet();
	}

	/** 画面の右上に短い通知を出す（設定で切ってあれば出さない）。どのスレッドから呼んでもよい。 */
	static void toast(Component message) {
		if (!Config.toasts()) {
			return;
		}
		Minecraft mc = Minecraft.getInstance();
		mc.execute(() -> SystemToast.add(mc.getToasts(), TOAST, Component.translatable("langfill.title"), message));
	}

	private static Path noticeFile() {
		return FMLPaths.GAMEDIR.get().resolve(MOD_ID).resolve("notice-shown");
	}

	/** 説明の画面を見せた、と覚える（次の起動からは出さない）。 */
	static void noticeShown() {
		noticeDone = true;
		noticeSeen = true;
		try {
			Files.createDirectories(noticeFile().getParent());
			Files.writeString(noticeFile(), "1");
		} catch (Exception e) {
			LOGGER.warn("LangFill: 説明を見せた記録を保存できなかった（{}）", e.toString());
		}
	}

	private static void onClientTick(ClientTickEvent.Post event) {
		Minecraft mc = Minecraft.getInstance();
		while (OPEN_KEY.consumeClick()) {
			if (mc.screen == null) {
				mc.setScreen(new StatusScreen(null));
			}
		}
		notice(mc);
		if (!reloadWanted) {
			return;
		}
		if (mc.getOverlay() != null) {  // リソースの読み込みの途中。終わってからにする
			return;
		}
		reloadWanted = false;
		LOGGER.info("LangFill: 言語を読み込み直す");
		mc.getLanguageManager().onResourceManagerReload(mc.getResourceManager());
	}

	/**
	 * 説明の画面を、まだ見せていなければ出す。出すのは、LangFill が動く状態（切っていない・訳を当てる言語）で、タイトル画面にいる時。
	 * 起動した時の言語が違っても、後で日本語に切り替えてタイトル画面に戻った時に出る。
	 * ワールドの中で切り替えた時は、画面を割り込ませずに通知だけ出して、説明は次にタイトル画面に戻った時に出す。
	 */
	private static void notice(Minecraft mc) {
		if (noticeDone || !Config.enabled() || mc.getOverlay() != null) {
			return;
		}
		if (noticeSeen == null) {
			noticeSeen = Files.exists(noticeFile());
		}
		if (noticeSeen) {
			noticeDone = true;
			return;
		}
		boolean supported = LOCALES.contains(mc.options.languageCode);
		if (mc.screen instanceof TitleScreen) {
			if (supported) {
				mc.setScreen(new AboutScreen(mc.screen, AboutScreen.Mode.FIRST_RUN, null));
			} else if (!offerChecked) {
				// ゲームの言語が日本語でない。PC の言語が日本語の時だけ、説明と一緒に、日本語に切り替えるかを聞く
				offerChecked = true;
				Map<String, String> japanese = osIsJapanese() ? japaneseTexts(mc) : null;
				if (japanese != null && mc.getLanguageManager().getLanguage("ja_jp") != null) {
					mc.setScreen(new AboutScreen(mc.screen, AboutScreen.Mode.OFFER, japanese));
				}
			}
		} else if (supported && mc.level != null && session != null && !startToastShown) {
			startToastShown = true;
			mc.getToasts().addToast(SystemToast.multiline(mc, TOAST, Component.translatable("langfill.title"),
					Component.translatable("langfill.toast.started")));
		}
	}

	private static boolean osIsJapanese() {
		return "ja".equals(System.getProperty("langfill.debugOsLanguage", Locale.getDefault().getLanguage()));
	}

	/** この MOD の日本語の文（キー → 文）。ゲームの言語が日本語でない時に、日本語で画面を出すために読む。 */
	private static Map<String, String> japaneseTexts(Minecraft mc) {
		ResourceLocation file = ResourceLocation.tryBuild(MOD_ID, "lang/ja_jp.json");
		try (Reader reader = mc.getResourceManager().openAsReader(file)) {
			return RawLang.parse(reader);
		} catch (Exception e) {
			LOGGER.warn("LangFill: 日本語の文を読めなかった（{}）", e.toString());
			return null;
		}
	}

	/** 画面に出す、その言語の名前（例: English (US)）。 */
	static String languageName(String code) {
		LanguageInfo info = Minecraft.getInstance().getLanguageManager().getLanguage(code);
		return info == null ? code : info.name() + " (" + info.region() + ")";
	}

	/** ゲームの言語を日本語に切り替える（説明の画面の「日本語に切り替える」）。設定の言語の画面で選んだ時と同じことをする。 */
	static void switchToJapanese() {
		Minecraft mc = Minecraft.getInstance();
		LOGGER.info("LangFill: ゲームの言語を {} から ja_jp に切り替える", mc.options.languageCode);
		mc.getLanguageManager().setSelected("ja_jp");
		mc.options.languageCode = "ja_jp";
		mc.reloadResourcePacks();
		mc.options.save();
	}

	// ---------------------------------------------------------------- 画面に出す中身

	enum Phase {
		/** 設定で切ってある */
		DISABLED,
		/** ゲームの言語に対応していない */
		UNSUPPORTED,
		/** 起動の時の用意の途中 */
		PREPARING,
		READY
	}

	/**
	 * 画面に出す中身（作った時点の写し。後から変わらない）。
	 *
	 * @param server サーバーのホスト（設定が空なら空）
	 * @param busy サーバーに確かめている途中
	 * @param lastContact 最後にサーバーから答えをもらった時刻（エポックからの秒。無ければ 0）
	 * @param stop 最後に確かめた時に、途中でやめた理由
	 * @param applied 言語の表に当てた訳の数
	 * @param quests 手元にあるクエストの訳の数（クエストを切ってある時は -1）
	 */
	record StatusView(Phase phase, String locale, String server, boolean busy, long lastContact, Fetcher.Stop stop,
			int applied, int quests, boolean questsInstalled, List<ModStatus.Row> rows, ModStatus.Summary summary) {
	}

	/** 画面に出す中身を作る。ファイルを読むので、ゲームのメインのスレッドでは呼ばない。 */
	static StatusView view(String locale) {
		boolean ftb = ModList.get().isLoaded("ftbquests");
		String server = host(Config.serverUrl());
		Session s = session(locale);
		if (s == null || s.store == null) {
			Phase phase = !Config.enabled() ? Phase.DISABLED : s == null ? Phase.UNSUPPORTED : Phase.PREPARING;
			return new StatusView(phase, locale, server, s != null, 0, Fetcher.Stop.NONE, 0, -1, ftb, List.of(),
					ModStatus.summary(List.of()));
		}
		Map<String, Store.Check> checks = s.store.loadState(locale);
		long last = checks.values().stream().mapToLong(check -> check.checked).max().orElse(0);
		List<ModStatus.Row> rows = ModStatus.rows(s.names, s.infos, checks, Config.disabledNamespaces());
		Fetcher.Result result = s.lastResult;
		QuestCache cache = s.quests;
		return new StatusView(Phase.READY, locale, server, s.busy, last, result == null ? Fetcher.Stop.NONE : result.stop,
				s.applied, Config.quests() && cache != null ? cache.size() : -1, ftb, rows, ModStatus.summary(rows));
	}

	private static String host(String url) {
		try {
			URI uri = URI.create(url);
			if (uri.getHost() == null) {
				return "";
			}
			return uri.getPort() < 0 ? uri.getHost() : uri.getHost() + ":" + uri.getPort();
		} catch (RuntimeException e) {
			return "";
		}
	}

	/** 画面の「LangFill」の切り替え。訳は、言語を読み込み直してすぐ当てる・外す。 */
	static void setEnabled(boolean value) {
		if (Config.setEnabled(value)) {
			LOGGER.info("LangFill: 画面から {} にした", value ? "有効" : "無効");
			requestReload();
		}
		changed();
	}

	/** 画面の「クエストの翻訳」の切り替え。効くのは、次にクエストの表が届いた時（ワールドに入り直した時）から。 */
	static void setQuests(boolean value) {
		Config.setQuests(value);
		Session s = session;
		if (value && s != null) {
			s.ensureQuests();
		}
		changed();
	}

	/** 画面の、MOD ごとの切り替え。 */
	static void setNamespacesDisabled(List<String> namespaces, boolean disabled) {
		if (Config.setNamespacesDisabled(namespaces, disabled)) {
			requestReload();
		}
		changed();
	}

	/** 画面の「更新を確認」。前に確かめてからの時間に関係なく、全部の jar とクエストをサーバーに確かめる。 */
	static void checkNow() {
		Session s = session;
		if (s != null) {
			s.recheck();
		}
	}

	/** 1 つの言語の分の用意。 */
	static final class Session {
		final String locale;
		private final CountDownLatch ready = new CountDownLatch(1);
		private volatile Index index = new Index();
		/** 言語の読み込みが、束の用意より先に来た。用意ができたら読み込み直す */
		private volatile boolean missedLoad;
		/** 最後の言語の読み込みが使った束（まだ読み込みが来ていなければ null） */
		private volatile Index used;
		private volatile Store store;
		private volatile Fetcher fetcher;
		/** クエストの訳の手元の保存（読めるまでは null） */
		private volatile QuestCache quests;
		private final List<Runnable> questWaiters = new ArrayList<>();
		// 画面に出す分
		/** jar の SHA-1 → 画面に出す名前 */
		private volatile Map<String, String> names = Map.of();
		/** jar の SHA-1 → 手元の束の要る所 */
		private volatile Map<String, ModStatus.Info> infos = Map.of();
		private volatile Set<String> sha1s = Set.of();
		private volatile boolean busy = true;
		private volatile Fetcher.Result lastResult;
		private volatile int applied;

		Session(String locale) {
			this.locale = locale;
		}

		/** 束の用意ができていれば、それを返す。できていなければ少しだけ待ち、だめなら null（後で読み込み直す）。 */
		Index index(long waitMillis) {
			try {
				if (ready.await(waitMillis, TimeUnit.MILLISECONDS)) {
					return use();
				}
			} catch (InterruptedException e) {
				Thread.currentThread().interrupt();
			}
			missedLoad = true;
			if (ready.getCount() == 0) {  // 待つのをやめた直後に用意ができた
				return use();
			}
			return null;
		}

		/** 今の束を「言語の読み込みが使った束」として覚えて返す。束の差し替え（{@link #replace}）と同時には動かない。 */
		private synchronized Index use() {
			used = index;
			return used;
		}

		/** 束を新しい物に差し替える。言語の読み込みがもう前の束を使っていたら true（読み込み直しが要る）。 */
		private synchronized boolean replace(Index fresh) {
			index = fresh;
			return missedLoad || used != null && used != fresh;
		}

		/** 言語の表に当てた訳の数を覚える（画面に出す）。 */
		void applied(int count) {
			applied = count;
			changed();
		}

		QuestCache quests() {
			return quests;
		}

		/** クエストの訳の手元の保存が読めた時に呼ぶ（もう読めていれば、すぐ呼ぶ）。 */
		void whenQuestsReady(Runnable then) {
			synchronized (questWaiters) {
				if (quests == null) {
					questWaiters.add(then);
					return;
				}
			}
			then.run();
		}

		/** クエストの訳の手元の保存を、まだなら読む（起動の時はクエストを切ってあって、後から画面で入れた時）。 */
		void ensureQuests() {
			WORKER.execute(() -> {
				Store store = this.store;
				if (store != null && quests == null) {
					loadQuests(store);
				}
			});
		}

		private void loadQuests(Store store) {
			QuestCache loaded = QuestCache.load(store.questCacheFile(locale));
			List<Runnable> waiters;
			synchronized (questWaiters) {
				quests = loaded;
				waiters = new ArrayList<>(questWaiters);
				questWaiters.clear();
			}
			LOGGER.info("LangFill: クエストの手元の訳 {} 個", loaded.size());
			waiters.forEach(Runnable::run);
			changed();
		}

		/**
		 * 裏のスレッドで、クエストの訳をサーバーに聞く。終わったら done に、訳が変わった数（増えた・直された・無くなった）を渡す。
		 *
		 * @param everything asks が、聞ける全部（確かめ直し）か。この時だけ、前の ETag を使い、確かめ直した時刻を記録する
		 */
		void askQuests(List<QuestFiller.Ask> asks, boolean everything, IntConsumer done) {
			WORKER.execute(() -> {
				int changed = 0;
				try {
					Fetcher f = fetcher;
					QuestCache cache = quests;
					if (f != null && cache != null) {
						long t0 = System.nanoTime();
						Fetcher.Lookup result = f.lookup(QuestFiller.NAMESPACE, asks, everything ? cache.etags() : Map.of());
						changed = cache.record(result.answered, result.found);
						if (everything) {
							cache.checked(System.currentTimeMillis() / 1000, result.etags);
						}
						cache.save(store.questCacheFile(locale));
						LOGGER.info("LangFill: クエスト: サーバーに {} 個聞いて、前と同じ答え {} 個、訳が変わった {} 個（手元の訳 {} 個、{} ms）",
								asks.size(), result.unchanged, changed, cache.size(), (System.nanoTime() - t0) / 1_000_000);
						if (changed > 0) {
							toast(Component.translatable("langfill.toast.quests", changed));
						}
					}
				} catch (InterruptedException e) {
					Thread.currentThread().interrupt();
				} catch (Throwable t) {
					LOGGER.warn("LangFill: クエストの訳を聞けなかった（{}）", t.toString());
				} finally {
					LangFill.changed();
					done.accept(changed);
				}
			});
		}

		/** 画面の「更新を確認」。もう確かめている途中なら何もしない。 */
		void recheck() {
			synchronized (this) {
				if (busy) {
					return;
				}
				busy = true;
			}
			changed();
			WORKER.execute(() -> {
				try {
					fetch(true);
					// クエストは、次に表を当てる時に全部を聞き直す（前の ETag を使うので、変わっていなければ本文は返らない）
					QuestCache cache = quests;
					if (cache != null) {
						cache.checked(0, cache.etags());
						Minecraft.getInstance().execute(QuestHook::refresh);
					}
				} catch (Throwable t) {
					LOGGER.error("LangFill: 更新の確認に失敗した", t);
				} finally {
					busy = false;
					changed();
				}
			});
		}

		private void run() {
			try {
				long t0 = System.nanoTime();
				Store store = new Store(FMLPaths.GAMEDIR.get().resolve(MOD_ID));
				Map<Path, String> installed = Jars.installed();
				Map<Path, String> hashes = store.jarHashes(new ArrayList<>(installed.keySet()));
				Map<String, String> names = new LinkedHashMap<>();
				hashes.forEach((path, sha1) -> names.putIfAbsent(sha1, installed.get(path)));
				this.names = names;
				sha1s = new LinkedHashSet<>(hashes.values());
				Map<String, Bundle> bundles = store.loadBundles(locale, sha1s);
				infos = summarize(bundles);
				index = Index.of(bundles.values());
				this.store = store;
				ready.countDown();
				LOGGER.info("LangFill: jar {} 個、手元の訳 {} 個（{}、{} ms）", sha1s.size(), index.size(), locale,
						(System.nanoTime() - t0) / 1_000_000);
				if (missedLoad && !index.isEmpty()) {
					requestReload();
				}
				String url = Config.serverUrl();
				if (!url.isEmpty()) {
					fetcher = new Fetcher(store, url, locale, "LangFill/" + version,
							() -> System.currentTimeMillis() / 1000, message -> LOGGER.warn("LangFill: {}", message));
				}
				if (Config.quests()) {
					loadQuests(store);
				}
				changed();
				long delay = Long.getLong("langfill.debugDelayMs", 0L);  // 確認用: サーバーに聞くのを遅らせる
				if (delay > 0) {
					Thread.sleep(delay);
				}
				fetch(false);
			} catch (Throwable t) {  // ここで失敗しても、ゲームは止めない
				LOGGER.error("LangFill: 用意に失敗した", t);
			} finally {
				ready.countDown();
				busy = false;
				changed();
			}
		}

		/** サーバーに束を確かめに行く（裏のスレッドで呼ぶ）。 */
		private void fetch(boolean force) {
			Fetcher fetcher = this.fetcher;
			Store store = this.store;
			if (fetcher == null || store == null) {
				LOGGER.info("LangFill: サーバーの URL が空なので、つながない");
				return;
			}
			Fetcher.Result result = fetcher.run(sha1s, force);
			lastResult = result;
			LOGGER.info("LangFill: サーバー（{}）: {}", Config.serverUrl(), result);
			if (result.fresh > 0) {
				Map<String, Bundle> bundles = store.loadBundles(locale, sha1s);
				infos = summarize(bundles);
				// 言語の読み込みがもう済んでいる時だけ、読み込み直す（まだなら、これから来る読み込みが新しい束を使う）
				if (replace(Index.of(bundles.values()))) {
					requestReload();
				}
				toast(Component.translatable("langfill.toast.mods", result.fresh));
			}
		}

		private static Map<String, ModStatus.Info> summarize(Map<String, Bundle> bundles) {
			Map<String, ModStatus.Info> out = new LinkedHashMap<>();
			bundles.forEach((sha1, bundle) -> out.put(sha1, ModStatus.Info.of(bundle)));
			return out;
		}
	}
}
