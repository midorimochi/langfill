package midorimoti.langfill.mixin.ftbquests;

import java.util.List;

import midorimoti.langfill.QuestHook;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Pseudo;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.Coerce;
import org.spongepowered.asm.mixin.injection.Redirect;

/**
 * チャプターの一覧のボタンが、チャプターのサブタイトル（行のリスト）を読む所で、訳を当てたリストを渡す。
 * チャプターのサブタイトルは、ここでだけ画面に出す形に変えられる。
 */
@Pseudo
@Mixin(targets = "dev.ftb.mods.ftbquests.client.gui.quests.ChapterPanel$ChapterButton", remap = false)
public abstract class ChapterButtonMixin {
	@Redirect(method = "<init>", at = @At(value = "INVOKE", target = "Ldev/ftb/mods/ftbquests/quest/Chapter;getRawSubtitle()Ljava/util/List;"),
			require = 0, remap = false)
	private List<String> langfill$subtitle(@Coerce Object chapter) throws ReflectiveOperationException {
		return QuestHook.chapterSubtitle(chapter);
	}
}
