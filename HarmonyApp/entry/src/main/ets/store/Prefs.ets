import { preferences } from '@kit.ArkData';
import { common } from '@kit.AbilityKit';

/**
 * 轻量偏好：连接地址、设备名、提交方式、输入过的说明。
 * 配对令牌不进这里，走 Asset Store（见 Gateway）。
 */
export class Prefs {
  private static store: preferences.Preferences | null = null;

  static async init(ctx: common.Context): Promise<void> {
    if (Prefs.store) {
      return;
    }
    Prefs.store = await preferences.getPreferences(ctx, 'chatgpt_remote');
  }

  static getString(key: string, fallback: string): string {
    if (!Prefs.store) {
      return fallback;
    }
    const v = Prefs.store.getSync(key, fallback);
    return typeof v === 'string' ? v as string : fallback;
  }

  static setString(key: string, value: string): void {
    if (!Prefs.store) {
      return;
    }
    try {
      Prefs.store.putSync(key, value);
      Prefs.store.flush();
    } catch (e) {
      console.info('CR preference write failed');
    }
  }

  static getBool(key: string, fallback: boolean): boolean {
    if (!Prefs.store) {
      return fallback;
    }
    const v = Prefs.store.getSync(key, fallback);
    return typeof v === 'boolean' ? v as boolean : fallback;
  }

  static setBool(key: string, value: boolean): void {
    if (!Prefs.store) {
      return;
    }
    Prefs.store.putSync(key, value);
    Prefs.store.flush();
  }
}
