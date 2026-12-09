package midorimoti.langfill.mixin.ftbquests;

import java.util.List;
import java.util.stream.Stream;

import midorimoti.langfill.QuestHook;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.Pseudo;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.ModifyArg;
import org.spongepowered.asm.mixin.injection.Redirect;

/**
 * クエストのサブタイトルと説明文を、画面に出す形に変える直前で、元の文を訳に差し替える。
 * 説明文は行のリストで、行の数と順番は変えない（FTB Quests がページの区切りと画像の行を、元の行の番号で数える）。
 */
@Pseudo
@Mixin(targets = "dev.ftb.mods.ftbquests.quest.Quest", remap = false)
public abstract class QuestMixin {
	@ModifyArg(method = "getSubtitle", at = @At(value = "INVOKE",
			target = "Ldev/ftb/mods/ftbquests/util/TextUtils;parseRawText(Ljava/lang/String;)Lnet/minecraft/network/chat/Component;"),
			require = 0, remap = false)
	private String langfill$subtitle(String raw) {
		return QuestHook.questSubtitle(this, raw);
	}

	/** {@code getDescription} は、元の行のリストを stream にして 1 行ずつ変える。その stream を、訳を当てたリストの物にする。 */
	@Redirect(method = "getDescription", at = @At(value = "INVOKE", target = "Ljava/util/List;stream()Ljava/util/stream/Stream;"),
			require = 0, remap = false)
	private Stream<String> langfill$description(List<String> raw) {
		return QuestHook.questDescription(this, raw).stream();
	}
}
