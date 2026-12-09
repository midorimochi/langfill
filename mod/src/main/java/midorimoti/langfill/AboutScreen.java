package midorimoti.langfill;

import java.util.ArrayList;
import java.util.List;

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
	private final Screen parent;
	/** 最初の起動の時に、自分から出した画面か */
	private final boolean firstRun;
	private final HeaderAndFooterLayout layout = new HeaderAndFooterLayout(this);
	private MultiLineTextWidget body;

	AboutScreen(Screen parent, boolean firstRun) {
		super(Component.translatable("langfill.about.title"));
		this.parent = parent;
		this.firstRun = firstRun;
	}

	@Override
	protected void init() {
		layout.addTitleHeader(title, font);
		body = layout.addToContents(new MultiLineTextWidget(text(), font).setMaxWidth(width));
		LinearLayout buttons = layout.addToFooter(LinearLayout.horizontal().spacing(8));
		if (firstRun) {
			buttons.addChild(Button.builder(Component.translatable("langfill.about.open"), button -> {
				LangFill.noticeShown();
				minecraft.setScreen(new StatusScreen(parent));
			}).width(150).build());
			buttons.addChild(Button.builder(CommonComponents.GUI_OK, button -> onClose()).width(150).build());
		} else {
			buttons.addChild(Button.builder(CommonComponents.GUI_BACK, button -> onClose()).width(200).build());
		}
		layout.visitWidgets(this::addRenderableWidget);
		repositionElements();
	}

	@Override
	protected void repositionElements() {
		if (body != null) {
			body.setMessage(text());
			body.setMaxWidth(width);
		}
		layout.arrangeElements();
	}

	/** 説明の文。今の画面の幅に合わせて、ここで折り返す（ゲームの折り返しは、日本語の中の英語の単語の所で行の右が大きく空く）。 */
	private Component text() {
		int max = Math.min(380, width - 40);
		List<String> lines = new ArrayList<>();
		for (String key : List.of("langfill.about.what", "langfill.about.sent", "langfill.about.off")) {
			if (!lines.isEmpty()) {
				lines.add("");
			}
			lines.addAll(Wrap.wrap(Component.translatable(key).getString(), max, font::width));
		}
		return Component.literal(String.join("\n", lines));
	}

	@Override
	public void onClose() {
		if (firstRun) {
			LangFill.noticeShown();
		}
		minecraft.setScreen(parent);
	}
}
