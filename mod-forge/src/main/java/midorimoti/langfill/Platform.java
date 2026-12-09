package midorimoti.langfill;

import java.nio.file.Path;

import net.minecraft.client.Minecraft;
import net.minecraft.client.gui.components.toasts.SystemToast;
import net.minecraft.network.chat.Component;
import net.minecraftforge.fml.ModList;
import net.minecraftforge.fml.loading.FMLPaths;

/** ゲームの版で形が違う呼び出し（Forge 1.20.1 の分）。 */
final class Platform {
	/** この版では、通知の種類は決まった物からしか選べない */
	private static final SystemToast.SystemToastIds TOAST = SystemToast.SystemToastIds.PERIODIC_NOTIFICATION;

	private Platform() {
	}

	/** ゲームのフォルダー（この下の {@code langfill/} に保存する）。 */
	static Path gameDir() {
		return FMLPaths.GAMEDIR.get();
	}

	static boolean modLoaded(String modId) {
		return ModList.get().isLoaded(modId);
	}

	/**
	 * 画面の右上に通知を出す。ゲームのメインのスレッドで呼ぶ。
	 *
	 * @param multiline 長い文を折り返して出す
	 */
	static void toast(Minecraft mc, Component title, Component message, boolean multiline) {
		if (multiline) {
			mc.getToasts().addToast(SystemToast.multiline(mc, TOAST, title, message));
		} else {
			SystemToast.add(mc.getToasts(), TOAST, title, message);
		}
	}
}
