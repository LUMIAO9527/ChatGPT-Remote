/**
 * ChatGPT Remote 鸿蒙版设计令牌。
 * 墨白底色 + 纯绿点，与桌面浮层、手机网页保持同一品牌语言。
 */
export class Palette {
  readonly bg: string;
  readonly bgTop: string;
  readonly bgBottom: string;
  readonly bubbleUserTop: string;
  readonly bubbleUserBottom: string;
  readonly glassBar: string;
  readonly shadow: string;
  readonly surface: string;
  readonly surfaceHi: string;
  readonly stroke: string;
  readonly strokeSoft: string;
  readonly divider: string;
  readonly text: string;
  readonly textSub: string;
  readonly textFaint: string;
  readonly accent: string;
  readonly accentSoft: string;
  readonly bubbleUser: string;
  readonly bubbleAssistant: string;
  readonly bar: string;
  readonly danger: string;
  readonly warn: string;

  constructor(dark: boolean) {
    this.bg = dark ? '#0F1012' : '#F5F5F3';
    this.bgTop = dark ? '#15181B' : '#FAFAF8';
    this.bgBottom = dark ? '#0A0B0D' : '#F0F0EC';
    this.bubbleUserTop = dark ? '#1E4A3C' : '#E9F7F1';
    this.bubbleUserBottom = dark ? '#163A2F' : '#DDF1E8';
    this.glassBar = dark ? 'rgba(18,20,23,0.72)' : 'rgba(250,250,248,0.78)';
    this.shadow = dark ? 'rgba(0,0,0,0.45)' : 'rgba(15,23,42,0.10)';
    this.surface = dark ? 'rgba(255,255,255,0.06)' : '#FFFFFF';
    this.surfaceHi = dark ? 'rgba(255,255,255,0.10)' : '#FFFFFF';
    this.stroke = dark ? 'rgba(255,255,255,0.14)' : 'rgba(17,17,17,0.10)';
    this.strokeSoft = dark ? 'rgba(255,255,255,0.07)' : 'rgba(17,17,17,0.06)';
    this.divider = dark ? 'rgba(255,255,255,0.08)' : 'rgba(17,17,17,0.07)';
    this.text = dark ? '#F4F4F2' : '#171717';
    this.textSub = dark ? '#A8A8A5' : '#6B6B68';
    this.textFaint = dark ? '#7E7E7B' : '#9A9A96';
    this.accent = '#10A37F';
    this.accentSoft = dark ? 'rgba(16,163,127,0.16)' : 'rgba(16,163,127,0.10)';
    this.bubbleUser = dark ? '#1F3B33' : '#E8F5F0';
    this.bubbleAssistant = dark ? 'rgba(255,255,255,0.045)' : '#FFFFFF';
    this.bar = dark ? 'rgba(15,16,18,0.86)' : 'rgba(245,245,243,0.88)';
    this.danger = dark ? '#FF6B6B' : '#D93B3B';
    this.warn = dark ? '#F5B942' : '#B7791F';
  }
}

export class T {
  static rCard: number = 20;
  static rSheet: number = 26;
  static rField: number = 16;
  static space4: number = 4;
  static space8: number = 8;
  static space12: number = 12;
  static space16: number = 16;
  static space24: number = 24;
  static rPill: number = 999;
  static page: number = 16;
  static gap: number = 10;
  static tMicro: number = 11;
  static tTiny: number = 12;
  static tCaption: number = 13;
  static tBody: number = 15;
  static tTitle: number = 17;
  static tSection: number = 19;
  static tHero: number = 28;
  static night: Palette = new Palette(true);
  static day: Palette = new Palette(false);

  static of(dark: boolean): Palette {
    return dark ? T.night : T.day;
  }
}
