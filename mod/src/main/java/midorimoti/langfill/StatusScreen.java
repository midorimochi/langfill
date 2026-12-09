package midorimoti.langfill;

import java.time.Instant;
import java.time.ZoneId;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.concurrent.CompletableFuture;

import midorimoti.langfill.core.Fetcher;
import midorimoti.langfill.core.ModStatus;
import midorimoti.langfill.core.Wrap;
import net.minecraft.ChatFormatting;
import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.GuiGraphics;
import net.minecraft.client.gui.components.Button;
import net.minecraft.client.gui.components.ContainerObjectSelectionList;
import net.minecraft.client.gui.components.CycleButton;
import net.minecraft.client.gui.components.Tooltip;
import net.minecraft.client.gui.components.events.GuiEventListener;
import net.minecraft.client.gui.layouts.HeaderAndFooterLayout;
import net.minecraft.client.gui.layouts.LinearLayout;
import net.minecraft.client.gui.narration.NarratableEntry;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.network.chat.CommonComponents;
import net.minecraft.network.chat.Component;
import net.minecraft.network.chat.MutableComponent;
import net.minecraft.util.FormattedCharSequence;

/**
 * LangFill の画面。上に今の状態（サーバー・当てている訳の数・MOD の内訳）、真ん中に MOD ごとの状態の一覧、
 * 下に切り替え（LangFill・クエスト・通知）と「更新を確認」。
 *
 * 一覧の中身はファイルから作るので、裏のスレッドで作ってもらい、できた写し（{@link LangFill.StatusView}）を受け取って出す。
 * ここ（ゲームのメインのスレッド）では、ファイルも通信も触らない。
 */
final class StatusScreen extends Screen {
	private static final int HEADER = 66;
	private static final int FOOTER = 58;
	private static final DateTimeFormatter TIME = DateTimeFormatter.ofPattern("MM/dd HH:mm").withZone(ZoneId.systemDefault());

	private final Screen parent;
	private final HeaderAndFooterLayout layout = new HeaderAndFooterLayout(this, HEADER, FOOTER);
	private ModList list;
	private Button checkButton;
	private CycleButton<Boolean> enabledButton;
	private CycleButton<Boolean> questsButton;
	private CycleButton<Boolean> toastsButton;
	private LangFill.StatusView view;
	/** 裏のスレッドが作った、まだ出していない写し */
	private volatile LangFill.StatusView arrived;
	private volatile boolean loading;
	private int shown = -1;

	StatusScreen(Screen parent) {
		super(Component.translatable("langfill.title"));
		this.parent = parent;
	}

	@Override
	protected void init() {
		list = layout.addToContents(new ModList());
		int w = Math.max(60, Math.min(130, (width - 16 - 8) / 3));
		LinearLayout rows = layout.addToFooter(LinearLayout.vertical().spacing(4));
		LinearLayout toggles = rows.addChild(LinearLayout.horizontal().spacing(4));
		enabledButton = toggles.addChild(CycleButton.onOffBuilder(Config.enabled())
				.create(0, 0, w, 20, Component.translatable("langfill.option.enabled"), (button, value) -> LangFill.setEnabled(value)));
		questsButton = toggles.addChild(CycleButton.onOffBuilder(Config.quests())
				.create(0, 0, w, 20, Component.translatable("langfill.option.quests"), (button, value) -> LangFill.setQuests(value)));
		toastsButton = toggles.addChild(CycleButton.onOffBuilder(Config.toasts())
				.create(0, 0, w, 20, Component.translatable("langfill.option.toasts"), (button, value) -> Config.setToasts(value)));
		toastsButton.setTooltip(Tooltip.create(tip("langfill.option.toasts.tooltip")));
		LinearLayout actions = rows.addChild(LinearLayout.horizontal().spacing(4));
		checkButton = actions.addChild(Button.builder(Component.translatable("langfill.button.check"), button -> {
			button.active = false;
			LangFill.checkNow();
		}).width(w).tooltip(Tooltip.create(tip("langfill.button.check.tooltip"))).build());
		actions.addChild(Button.builder(Component.translatable("langfill.button.about"),
				button -> minecraft.setScreen(new AboutScreen(this, AboutScreen.Mode.INFO, null))).width(w).build());
		actions.addChild(Button.builder(CommonComponents.GUI_DONE, button -> onClose()).width(w).build());
		layout.visitWidgets(this::addRenderableWidget);
		repositionElements();
		if (view != null) {
			show(view);
		}
	}

	@Override
	protected void repositionElements() {
		layout.arrangeElements();
		if (list != null) {
			list.updateSize(width, layout);
		}
	}

	@Override
	public void onClose() {
		minecraft.setScreen(parent);
	}

	@Override
	public void tick() {
		LangFill.StatusView fresh = arrived;
		if (fresh != null) {
			arrived = null;
			show(fresh);
		}
		int revision = LangFill.revision();
		if (!loading && shown != revision) {
			shown = revision;
			loading = true;
			String locale = minecraft.options.languageCode;
			CompletableFuture.supplyAsync(() -> LangFill.view(locale)).whenComplete((made, failed) -> {
				if (failed != null) {
					LangFill.LOGGER.warn("LangFill: 画面の中身を作れなかった（{}）", failed.toString());
				} else {
					arrived = made;
				}
				loading = false;
			});
		}
	}

	private void show(LangFill.StatusView fresh) {
		view = fresh;
		boolean ready = fresh.phase() == LangFill.Phase.READY;
		list.replace(fresh.rows());
		checkButton.active = ready && !fresh.busy() && !fresh.server().isEmpty();
		enabledButton.setValue(Config.enabled());
		questsButton.setValue(Config.quests());
		questsButton.active = fresh.questsInstalled();
		questsButton.setTooltip(Tooltip.create(
				tip(fresh.questsInstalled() ? "langfill.option.quests.tooltip" : "langfill.option.quests.missing")));
		toastsButton.setValue(Config.toasts());
	}

	@Override
	public void render(GuiGraphics graphics, int mouseX, int mouseY, float partialTick) {
		super.render(graphics, mouseX, mouseY, partialTick);
		graphics.drawCenteredString(font, title, width / 2, 6, 0xFFFFFF);
		int y = 19;
		for (Component line : headerLines()) {
			for (FormattedCharSequence part : font.split(line, width - 16)) {
				if (y > HEADER - 11) {
					break;
				}
				graphics.drawCenteredString(font, part, width / 2, y, 0xFFFFFF);
				y += 11;
			}
		}
	}

	private List<Component> headerLines() {
		LangFill.StatusView v = view;
		if (v == null) {
			return List.of(Component.translatable("langfill.status.preparing").withStyle(ChatFormatting.GRAY));
		}
		List<Component> lines = new ArrayList<>();
		switch (v.phase()) {
			case DISABLED -> lines.add(Component.translatable("langfill.status.disabled").withStyle(ChatFormatting.YELLOW));
			case UNSUPPORTED -> lines.add(Component.translatable("langfill.status.unsupported", v.locale()).withStyle(ChatFormatting.YELLOW));
			case PREPARING -> lines.add(Component.translatable("langfill.status.preparing").withStyle(ChatFormatting.GRAY));
			case READY -> {
				lines.add(connection(v));
				MutableComponent applied = Component.translatable("langfill.status.applied", number(v.applied()));
				if (v.questsInstalled()) {
					applied.append(Component.translatable(v.quests() < 0 ? "langfill.status.quests.off" : "langfill.status.quests",
							number(Math.max(0, v.quests()))));
				}
				lines.add(applied);
				ModStatus.Summary s = v.summary();
				lines.add(Component.translatable("langfill.status.mods", number(s.total()),
						number(s.count(ModStatus.State.TRANSLATED) + s.count(ModStatus.State.PARTIAL)),
						number(s.count(ModStatus.State.QUEUED) + s.count(ModStatus.State.UNTRANSLATED)
								+ s.count(ModStatus.State.REFUSED) + s.count(ModStatus.State.UNKNOWN)),
						number(s.count(ModStatus.State.UNAVAILABLE) + s.count(ModStatus.State.FAILED)),
						number(s.count(ModStatus.State.COMPLETE))).withStyle(ChatFormatting.GRAY));
			}
		}
		return lines;
	}

	private static Component connection(LangFill.StatusView v) {
		if (v.server().isEmpty()) {
			return Component.translatable("langfill.status.offline").withStyle(ChatFormatting.YELLOW);
		}
		if (v.busy()) {
			return Component.translatable("langfill.status.checking", v.server()).withStyle(ChatFormatting.GRAY);
		}
		if (v.stop() == Fetcher.Stop.UNREACHABLE) {
			return Component.translatable("langfill.status.unreachable", v.server()).withStyle(ChatFormatting.RED);
		}
		if (v.stop() == Fetcher.Stop.RATE_LIMITED) {
			return Component.translatable("langfill.status.limited", v.server()).withStyle(ChatFormatting.YELLOW);
		}
		if (v.lastContact() <= 0) {
			return Component.translatable("langfill.status.never", v.server()).withStyle(ChatFormatting.GRAY);
		}
		return Component.translatable("langfill.status.ok", v.server(), TIME.format(Instant.ofEpochSecond(v.lastContact())))
				.withStyle(ChatFormatting.GREEN);
	}

	/**
	 * ツールチップの文。ここで折り返してから渡す（ゲームの折り返しは空白で切るので、日本語の中に英語の単語があると行が崩れる）。
	 * 幅はゲームのツールチップと同じ 170。
	 */
	private Component tip(String key) {
		return Component.literal(String.join("\n", Wrap.wrap(Component.translatable(key).getString(), 170, font::width)));
	}

	private static String number(int value) {
		return String.format(Locale.ROOT, "%,d", value);
	}

	private static Component stateText(ModStatus.Row row) {
		return switch (row.state()) {
			case TRANSLATED -> Component.translatable("langfill.mod.translated", number(row.translations())).withStyle(ChatFormatting.GREEN);
			case PARTIAL -> Component.translatable("langfill.mod.partial", number(row.translations()), row.percent()).withStyle(ChatFormatting.GREEN);
			case QUEUED -> Component.translatable("langfill.mod.queued").withStyle(ChatFormatting.YELLOW);
			case UNTRANSLATED -> Component.translatable("langfill.mod.untranslated").withStyle(ChatFormatting.YELLOW);
			case REFUSED -> Component.translatable("langfill.mod.refused").withStyle(ChatFormatting.YELLOW);
			case UNKNOWN -> Component.translatable("langfill.mod.unknown").withStyle(ChatFormatting.GRAY);
			case FAILED -> Component.translatable("langfill.mod.failed").withStyle(ChatFormatting.RED);
			case UNAVAILABLE -> Component.translatable("langfill.mod.unavailable").withStyle(ChatFormatting.GRAY);
			case COMPLETE -> Component.translatable("langfill.mod.complete").withStyle(ChatFormatting.GRAY);
		};
	}

	/** MOD ごとの状態の一覧。 */
	private final class ModList extends ContainerObjectSelectionList<ModRow> {
		ModList() {
			super(Minecraft.getInstance(), StatusScreen.this.width, StatusScreen.this.layout.getContentHeight(),
					StatusScreen.this.layout.getHeaderHeight(), 22);
		}

		@Override
		public int getRowWidth() {
			return Math.min(440, width - 36);
		}

		/** 中身を入れ替える（スクロールの位置は保つ）。 */
		void replace(List<ModStatus.Row> rows) {
			double scroll = getScrollAmount();
			List<ModRow> entries = new ArrayList<>(rows.size());
			for (ModStatus.Row row : rows) {
				entries.add(new ModRow(row));
			}
			replaceEntries(entries);
			setScrollAmount(scroll);
		}
	}

	private final class ModRow extends ContainerObjectSelectionList.Entry<ModRow> {
		private final ModStatus.Row row;
		private final Component state;
		private final Component hint;
		private final CycleButton<Boolean> toggle;

		ModRow(ModStatus.Row row) {
			this.row = row;
			this.state = stateText(row);
			this.hint = tip("langfill.mod.tooltip." + row.state().name().toLowerCase(Locale.ROOT));
			Component toggleHint = tip("langfill.mod.toggle.tooltip");
			// 訳がある MOD だけ、その MOD の訳を使うかを切り替えられる
			this.toggle = row.translations() == 0 ? null : CycleButton.onOffBuilder(!row.disabled()).displayOnlyValue()
					.withTooltip(value -> Tooltip.create(toggleHint))
					.create(0, 0, 36, 18, Component.literal(row.name()),
							(button, value) -> LangFill.setNamespacesDisabled(row.namespaces(), !value));
		}

		@Override
		public void render(GuiGraphics graphics, int index, int top, int left, int width, int height, int mouseX, int mouseY,
				boolean hovered, float partialTick) {
			int right = left + width - 4;
			if (toggle != null) {
				toggle.setX(right - 36);
				toggle.setY(top);
				toggle.render(graphics, mouseX, mouseY, partialTick);
				right -= 42;
			}
			int stateWidth = font.width(state);
			// 訳を切ってある MOD は、状態も灰色にする
			graphics.drawString(font, row.disabled() ? state.copy().withStyle(ChatFormatting.DARK_GRAY) : state,
					right - stateWidth, top + 5, 0xFFFFFF);
			int room = right - stateWidth - 8 - left;
			String name = row.name();
			if (font.width(name) > room) {
				name = font.plainSubstrByWidth(name, Math.max(0, room - font.width("…"))) + "…";
			}
			graphics.drawString(font, name, left + 2, top + 5, row.disabled() ? 0x808080 : 0xFFFFFF);
			if (hovered && (toggle == null || mouseX < right)) {
				setTooltipForNextRenderPass(hint);
			}
		}

		@Override
		public List<? extends GuiEventListener> children() {
			return toggle == null ? List.of() : List.of(toggle);
		}

		@Override
		public List<? extends NarratableEntry> narratables() {
			return toggle == null ? List.of() : List.of(toggle);
		}
	}
}
