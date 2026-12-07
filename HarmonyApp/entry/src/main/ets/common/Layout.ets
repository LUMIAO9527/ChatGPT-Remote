import { window, display } from '@kit.ArkUI';
import { common } from '@kit.AbilityKit';

/** 安全区与断点，避免页面写死刘海高度。 */
export class Layout {
  static top: number = 40;
  static bottom: number = 12;
  static width: number = 360;
  static height: number = 780;
  static wide: boolean = false;

  static async init(ctx: common.Context): Promise<void> {
    try {
      const d = display.getDefaultDisplaySync();
      const density = d.densityPixels > 0 ? d.densityPixels : 3;
      Layout.width = d.width / density;
      Layout.height = d.height / density;
      Layout.wide = Layout.width >= 600;
    } catch (e) {
      Layout.width = 360;
      Layout.height = 780;
    }
    try {
      const w = await window.getLastWindow(ctx);
      const sys = w.getWindowAvoidArea(window.AvoidAreaType.TYPE_SYSTEM);
      const ind = w.getWindowAvoidArea(window.AvoidAreaType.TYPE_NAVIGATION_INDICATOR);
      Layout.top = Math.max(px2vp(sys.topRect.height), 24);
      Layout.bottom = Math.max(px2vp(ind.bottomRect.height), 8);
    } catch (e) {
      Layout.top = 40;
      Layout.bottom = 12;
    }
    AppStorage.setOrCreate<number>('safeTop', Layout.top);
    AppStorage.setOrCreate<number>('safeBottom', Layout.bottom);
    AppStorage.setOrCreate<boolean>('screenWide', Layout.wide);
  }

  /** 折叠屏展开、横屏或自由窗口拖拽时重算断点。 */
  static onResize(widthPx: number, heightPx: number): void {
    try {
      const d = display.getDefaultDisplaySync();
      const density = d.densityPixels > 0 ? d.densityPixels : 3;
      const w = widthPx / density;
      if (Math.abs(w - Layout.width) < 1) {
        return;
      }
      Layout.width = w;
      Layout.height = heightPx / density;
      Layout.wide = Layout.width >= 600;
      AppStorage.setOrCreate<boolean>('screenWide', Layout.wide);
    } catch (e) {
      console.info('CR layout resize failed');
    }
  }

  static topInset(): number {
    return (AppStorage.get<number>('safeTop') ?? Layout.top) + 6;
  }

  static bottomInset(): number {
    return AppStorage.get<number>('safeBottom') ?? Layout.bottom;
  }

  static isWide(): boolean {
    return AppStorage.get<boolean>('screenWide') ?? Layout.wide;
  }

  static contentWidth(): number {
    if (!Layout.isWide()) {
      return Layout.width;
    }
    return Math.min(Layout.width - 96, 880);
  }
}
