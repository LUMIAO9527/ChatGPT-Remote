import { UIAbility, Configuration, ConfigurationConstant, Want } from '@kit.AbilityKit';
import { KeyboardAvoidMode, window } from '@kit.ArkUI';
import { ThemeStore } from '../store/ThemeStore';
import { Layout } from '../common/Layout';

export default class EntryAbility extends UIAbility {
  private mainWindow: window.Window | null = null;
  private keyboardHeightChanged = (height: number): void => {
    AppStorage.setOrCreate<boolean>('keyboardVisible', height > 0);
  };

  private captureLink(want: Want): void {
    if (want.uri?.startsWith('chatgptremote://pair?url=')) {
      AppStorage.setOrCreate<string>('pairLink',want.uri);
    }
  }

  onCreate(want: Want): void {
    this.captureLink(want);
    this.onConfigurationUpdate(this.context.config);
  }

  onNewWant(want: Want): void { this.captureLink(want); }

  onConfigurationUpdate(config: Configuration): void {
    if (config.colorMode !== undefined &&
        config.colorMode !== ConfigurationConstant.ColorMode.COLOR_MODE_NOT_SET) {
      ThemeStore.updateSystem(config.colorMode === ConfigurationConstant.ColorMode.COLOR_MODE_DARK);
      this.setBars();
    }
  }

  private setBars(): void {
    const ink = ThemeStore.isDark() ? '#FFFFFF' : '#171717';
    this.mainWindow?.setWindowSystemBarProperties({
      statusBarContentColor:ink,navigationBarContentColor:ink
    }).catch(() => {});
  }

  onWindowStageCreate(stage: window.WindowStage): void {
    ThemeStore.init();
    Layout.init(this.context);
    stage.getMainWindow().then((main: window.Window) => {
      this.mainWindow=main;
      main.setWindowLayoutFullScreen(true).catch(() => {});
      main.on('windowSizeChange',(size: window.Size) => Layout.onResize(size.width,size.height));
      main.on('keyboardHeightChange', this.keyboardHeightChanged);
      this.setBars();
    }).catch(() => {});
    stage.loadContent('pages/Index',(error) => {
      if (!error.code) stage.getMainWindowSync().getUIContext().setKeyboardAvoidMode(KeyboardAvoidMode.RESIZE);
    });
  }

  onWindowStageDestroy(): void {
    this.mainWindow?.off('keyboardHeightChange', this.keyboardHeightChanged);
    this.mainWindow = null;
    this.keyboardHeightChanged(0);
  }
}
