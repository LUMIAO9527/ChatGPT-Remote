import { Prefs } from './Prefs';

/**
 * 主题状态：只维护深浅色一个开关，颜色令牌在 Theme.ets 里。
 * 页面通过 @StorageProp('isDark') 订阅，切换时整棵树重绘。
 */
export class ThemeStore {
  static init(): void {
    let mode = Prefs.getString('themeMode', 'system');
    if (mode === 'manual') {
      mode = Prefs.getBool('darkMode', false) ? 'dark' : 'light';
      Prefs.setString('themeMode', mode);
    }
    if (mode !== 'system' && mode !== 'light' && mode !== 'dark') {
      mode = 'system';
    }
    AppStorage.setOrCreate<string>('themeMode', mode);
    if (AppStorage.get<boolean>('isDark') === undefined || mode !== 'system') {
      const dark = mode === 'dark' ||
        (mode === 'system' && (AppStorage.get<boolean>('systemDark') ?? false));
      AppStorage.setOrCreate<boolean>('isDark', dark);
    }
  }

  static updateColors(dark: boolean): void {
    AppStorage.setOrCreate<boolean>('isDark', dark);
  }

  /** 记录系统深浅色，供“跟随系统”立即生效。 */
  static updateSystem(dark: boolean): void {
    AppStorage.setOrCreate<boolean>('systemDark', dark);
    if ((AppStorage.get<string>('themeMode') ?? 'system') === 'system') {
      AppStorage.setOrCreate<boolean>('isDark', dark);
    }
  }

  static setMode(mode: string): void {
    AppStorage.setOrCreate<string>('themeMode', mode);
    Prefs.setString('themeMode', mode);
    if (mode === 'system') {
      ThemeStore.updateColors(AppStorage.get<boolean>('systemDark') ?? false);
      return;
    }
    const dark = mode === 'dark';
    ThemeStore.updateColors(dark);
    Prefs.setBool('darkMode', dark);
  }

  static mode(): string {
    return AppStorage.get<string>('themeMode') ?? 'system';
  }

  static toggle(): void {
    const dark = AppStorage.get<boolean>('isDark') ?? false;
    AppStorage.setOrCreate<boolean>('isDark', !dark);
    AppStorage.setOrCreate<string>('themeMode', 'manual');
  }

  static isDark(): boolean {
    return AppStorage.get<boolean>('isDark') ?? false;
  }
}
