package midorimoti.langfill.mixin;

import java.util.List;
import java.util.Map;

import com.llamalad7.mixinextras.sugar.Local;
import midorimoti.langfill.LanguageHook;
import net.minecraft.client.resources.language.ClientLanguage;
import net.minecraft.server.packs.resources.ResourceManager;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.At;
import org.spongepowered.asm.mixin.injection.ModifyArg;

/**
 * 言語の表（キー → 表示する文）ができあがって、変えられない形に写される直前に、束の訳を当てる。
 *
 * {@code loadFrom} は en_us と今の言語の lang を、全部のリソースパックの分まで 1 つの表に読み込む。
 * その後で当てるので、リソースパックの順番を気にしなくてよい（訳がもうあるキーは上書きしない）。
 * {@code ImmutableMap.copyOf} は 2 回呼ばれる。1 回目が文字列の表。
 */
@Mixin(ClientLanguage.class)
public abstract class ClientLanguageMixin {
	@ModifyArg(method = "loadFrom", at = @At(value = "INVOKE",
			target = "Lcom/google/common/collect/ImmutableMap;copyOf(Ljava/util/Map;)Lcom/google/common/collect/ImmutableMap;",
			ordinal = 0, remap = false))
	private static Map<String, String> langfill$fill(Map<String, String> table,
			@Local(argsOnly = true) ResourceManager resources, @Local(argsOnly = true) List<String> languages) {
		LanguageHook.fill(table, resources, languages);
		return table;
	}
}
