package midorimoti.langfill;

import java.util.ArrayList;
import java.util.List;
import java.util.Map;

import midorimoti.langfill.core.Wrap;
import net.minecraft.client.gui.components.Button;
import net.minecraft.client.gui.components.MultiLineTextWidget;
import net.minecraft.client.gui.layouts.HeaderAndFooterLayout;
import net.minecraft.client.gui.layouts.LinearLayout;
import net.minecraft.client.gui.screens.Screen;
import net.minecraft.network.chat.CommonComponents;
import net.minecraft.network.chat.Component;

/**
 * 説明の画面: 何をする MOD か・サーバーに何を送るか・止め方。
 * 最初の起動の時に 1 回だけ、タイトル画面の前に出す（見せるだけ。送るかどうかは、ここでは変えない）。
 * {@link StatusScreen} の「説明」からも開ける。
 */
final class AboutScreen extends Screen {
	enum Mode {
		/** {@link StatusScreen} の「説明」から開いた */
		INFO,
		/** 最初の起動の時に、自分から出した */
		FIRST_RUN,
		/**
		 * 最初の起動の時に、ゲームの言語が日本語でなかった（PC の言語は日本語）。
		 * 説明と一緒に、ゲームの言語を日本語に切り替えるかを聞く。文は日本語で出す
		 */
		OFFER
	}

	private final Screen parent;
	private final Mode mode;
	/** OFFER の時だけ: 日本語の文（キー → 文）。ゲームの言語が日本語でないので、ゲームの言語の表からは引けない */
	private final Map<String, String> japanese;
	private final HeaderAndFooterLayout layout = new HeaderAndFooterLayout(this);
	private MultiLineTextWidget body;

	AboutScreen(Screen parent, Mode mode, Map<String, String> japanese) {
		super(Component.literal(text(japanese, "langfill.about.title")));
		this.parent = parent;
		this.mode = mode;
		this.japanese = japanese;
	}

	/** その文を、今のゲームの言語で（japanese があれば、そこから）取る。 */
	private static String text(Map<String, String> japanese, String key, Object... args) {
		if (japanese == null) {
			return Component.translatable(key, args).getString();
		}
		String value = japanese.get(key);
		try {
			return value == null ? key : String.format(value, args);
		} catch (RuntimeException e) {
			return value;
		}
	}

	private Component label(String key) {
		return Component.literal(text(japanese, key));
	}

	@Override
	protected void init() {
		layout.addTitleHeader(title, font);
		body = layout.addToContents(new MultiLineTextWidget(body(), font).setMaxWidth(width));
		LinearLayout buttons = layout.addToFooter(LinearLayout.horizontal().spacing(8));
		switch (mode) {
			case OFFER -> {
				buttons.addChild(Button.builder(label("langfill.about.switch"), button -> {
					LangFill.noticeShown();
					LangFill.switchToJapanese();
					minecraft.setScreen(parent);
				}).width(150).build());
				buttons.addChild(Button.builder(label("langfill.about.keep"), button -> onClose()).width(150).build());
			}
			case FIRST_RUN -> {
				buttons.addChild(Button.builder(label("langfill.about.open"), button -> {
					LangFill.noticeShown();
					minecraft.setScreen(new StatusScreen(parent));
				}).width(150).build());
				buttons.addChild(Button.builder(CommonComponents.GUI_OK, button -> onClose()).width(150).build());
			}
			case INFO -> buttons.addChild(Button.builder(CommonComponents.GUI_BACK, button -> onClose()).width(200).build());
		}
		layout.visitWidgets(this::addRenderableWidget);
		repositionElements();
	}

	@Override
	protected void repositionElements() {
		if (body != null) {
			body.setMessage(body());
			body.setMaxWidth(width);
		}
		layout.arrangeElements();
	}

	/** 説明の文。今の画面の幅に合わせて、ここで折り返す（ゲームの折り返しは、日本語の中の英語の単語の所で行の右が大きく空く）。 */
	private Component body() {
		int max = Math.min(380, width - 40);
		List<String> paragraphs = new ArrayList<>();
		if (mode == Mode.OFFER) {
			paragraphs.add(text(japanese, "langfill.about.language", LangFill.languageName(minecraft.options.languageCode)));
		}
		for (String key : List.of("langfill.about.what", "langfill.about.sent", "langfill.about.off")) {
			paragraphs.add(text(japanese, key));
		}
		List<String> lines = new ArrayList<>();
		for (String paragraph : paragraphs) {
			if (!lines.isEmpty()) {
				lines.add("");
			}
			lines.addAll(Wrap.wrap(paragraph, max, font::width));
		}
		return Component.literal(String.join("\n", lines));
	}

	@Override
	public void onClose() {
		if (mode != Mode.INFO) {
			LangFill.noticeShown();
		}
		minecraft.setScreen(parent);
	}
}
