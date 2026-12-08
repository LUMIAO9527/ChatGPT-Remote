import { common } from '@kit.AbilityKit';
import { curves } from '@kit.ArkUI';
import { util } from '@kit.ArkTS';
import { scanBarcode } from '@kit.ScanKit';
import { photoAccessHelper } from '@kit.MediaLibraryKit';
import { camera, cameraPicker } from '@kit.CameraKit';
import { fileIo, picker } from '@kit.CoreFileKit';
import { Layout } from '../common/Layout';
import { Palette } from '../common/Theme';
import { Prefs } from '../store/Prefs';
import { ComputerVault } from '../store/ComputerVault';
import {
  ConnectionRoute, NativeGateway, NxConnectionError, NxApproval, NxCommandPayload, NxContent, NxEvent, NxFile,
  NxHost, NxItem, NxModel, NxThread, SavedComputer, readRoutes
} from '../net/NativeGateway';

interface PendingCommand { id: string; thread: string; operation: string; }

function effortName(value: string): string {
  switch (value) {
    case 'none': return '无';
    case 'minimal': return '极低';
    case 'low': return '轻度';
    case 'medium': return '中';
    case 'high': return '高';
    case 'xhigh': return '极高';
    case 'auto': return '自动';
    default: return value === 'max' ? 'Max' : value === 'ultra' ? 'Ultra' : value;
  }
}
function routeName(value: string): string {
  return value === 'relay' ? '公网中继' : value === 'wifi' ? 'Wi-Fi' : 'Tailscale';
}
const ROUTE_MODES: string[] = ['relay', 'tailscale', 'wifi'];
function titleOf(thread: NxThread): string { return thread.name || thread.preview || '新对话'; }
function messageOf(item: NxItem): string {
  if (item.text) return item.text;
  if (item.content) return item.content.map((part: NxContent) => part.text ?? (part.path ? '附件' : '')).join('\n');
  if (item.command) return item.command + (item.aggregatedOutput ? '\n'+item.aggregatedOutput : '');
  return '';
}

@Entry
@Component
struct Index {
  @StorageLink('isDark') darkTheme: boolean = false;
  @StorageLink('safeTop') layoutTop: number = Layout.topInset();
  @StorageLink('safeBottom') layoutBottom: number = Layout.bottomInset();
  @StorageLink('keyboardVisible') @Watch('keyboardChanged') keyboardVisible: boolean = false;
  @State wide: boolean = false;
  @StorageLink('pairLink') @Watch('acceptLink') pairLink: string = '';
  @State computer: SavedComputer | null = null;
  @State online: boolean = false;
  @State sheetOpen: boolean = false;
  @State sheetKind: string = 'pair';
  @State pairText: string = '';
  @State routes: ConnectionRoute[] = [];
  @State routeNotice: string = '';
  @State repairing: boolean = false;
  @State notice: string = '';
  @State sideOpen: boolean = false;


  @State threads: NxThread[] = [];
  @State thread: NxThread | null = null;
  @State items: NxItem[] = [];
  @State approvals: NxApproval[] = [];
  @State models: NxModel[] = [];
  @State modelId: string = '';
  @State effort: string = '';
  @State input: string = '';
  @State editingMessage: boolean = false;
  @State files: NxFile[] = [];
  @State turn: string = '';
  @State busy: boolean = false;
  @State uncertain: boolean = false;
  @State nextThreads: string = '';
  @State nextItems: string = '';
  private api: NativeGateway | null = null;
  private scope: string = '';
  private viewEpoch: number = 0;
  private cursor: string = '';
  private seen: number = 0;
  private pending: PendingCommand | null = null;
  private retry: number = 0;
  private scroller: Scroller = new Scroller();
  private editor: TextAreaController = new TextAreaController();
  private follow: boolean = true;
  private drafts: Map<string,string> = new Map<string,string>();

  aboutToAppear(): void {
    Prefs.init(this.getUIContext().getHostContext() as common.UIAbilityContext).then(() => {
      this.acceptLink();
      this.computer = ComputerVault.load();
      if (this.computer) {
        const hostId = this.computer.hostId;
        if (hostId) {
          try { this.routes = readRoutes(JSON.parse(Prefs.getString('routes:' + hostId, '[]')) as ConnectionRoute[]); }
          catch (_) {}
        }
        this.api = new NativeGateway(this.computer);
        this.connect();
      }
    });
  }
  onPageShow(): void { if (this.api && !this.online) this.connect(); }
  onPageHide(): void {
    clearTimeout(this.retry);
    this.online = false;
    this.viewEpoch++;
    this.api?.stop();
  }
  onBackPress(): boolean {
    if (this.editingMessage && !this.sheetOpen) {
      this.editor.stopEditing();
      this.editMessage(false);
      return true;
    }
    if (this.sideOpen) { this.sideOpen=false; return true; }
    if (this.thread) { this.home(); return true; }
    return false;
  }

  private colors(): Palette { return new Palette(this.darkTheme); }
  private errorMessage(error: Error): string {
    if (error instanceof NxConnectionError) {
      if (error.message === 'wifi_subnet_mismatch') return '请加入电脑所在的局域网，或连接电脑热点';
      if (error.message === 'invalid_or_expired_ticket') return '配对码已过期，请在电脑上刷新';
      if (error.status === 401 || error.status === 403) return '请重新配对这台电脑';
    }
    return error.message?.includes('配对链接') ? error.message : '暂时无法连接电脑';
  }
  private acceptLink(): void {
    if (!this.pairLink.startsWith('chatgptremote://pair?url=')) return;
    const link=this.pairLink.slice('chatgptremote://pair?url='.length);
    this.pairLink='';
    try { this.pairText=decodeURIComponent(link); this.repairing=true; this.openSheet('pair'); } catch (_) {}
  }
  private async scan(): Promise<void> {
    try {
      const context = this.getUIContext().getHostContext() as common.UIAbilityContext;
      const result = await scanBarcode.startScanForResult(context);
      if (result.originalValue) { this.pairText=result.originalValue; await this.pair(); }
    } catch (_) {}
  }
  private async pair(): Promise<void> {
    if (!this.pairText || this.busy) return;
    this.busy=true;
    try {
      const target = NativeGateway.parsePair(this.pairText);
      const computer = await NativeGateway.pair(target,'鸿蒙设备');
      ComputerVault.save(computer);
      this.home();
      this.computer=computer;
      this.api=new NativeGateway(computer);
      this.routes=[];
      this.routeNotice='';
      this.repairing=false;
      this.scope='';
      this.pairText='';
      this.sheetOpen=false;
      await this.connect();
    } catch (error) { this.notice=this.errorMessage(error as Error); }
    finally { this.busy=false; }
  }
  private reconnect(): void {
    clearTimeout(this.retry);
    this.online=false;
    this.notice='连接中断，正在重连';
    this.retry=setTimeout(() => this.connect(),2500);
  }
  private updateRoutes(hostId: string, routes: ConnectionRoute[] | undefined): void {
    if (routes === undefined) return;
    const value = JSON.stringify(routes);
    if (value !== JSON.stringify(this.routes)) {
      this.routes = routes;
      Prefs.setString('routes:' + hostId, value);
    }
  }

  private async refreshRoutes(): Promise<void> {
    const api = this.api;
    const hostId = this.computer?.hostId;
    if (!api || !hostId || !this.online) return;
    try {
      const routes = await api.discover(hostId);
      if (this.api === api) this.updateRoutes(hostId, routes);
    } catch (_) {}
  }

  private async switchRoute(mode: string): Promise<void> {
    const previous = this.computer;
    const endpoint = this.routes.find((value: ConnectionRoute) => value.mode === mode);
    if (!previous?.hostId || !endpoint || previous.mode === mode || this.busy) return;
    const candidate: SavedComputer = {
      origin: endpoint.origin, mode: mode, route: endpoint.route, ca: endpoint.ca, wifiPrefix: endpoint.wifiPrefix,
      token: previous.token, name: previous.name, hostId: previous.hostId
    };
    this.busy = true;
    this.routeNotice = '';
    try {
      const api = new NativeGateway(candidate);
      const host = await api.connect();
      if (this.computer !== previous) return;
      ComputerVault.save(candidate);
      clearTimeout(this.retry);
      this.api?.stop();
      this.computer = candidate;
      this.api = api;
      await this.connect(host);
    } catch (error) {
      this.routeNotice = (error as Error).message === 'wifi_subnet_mismatch'
        ? this.errorMessage(error as Error) : '无法通过' + routeName(mode) + '连接';
    } finally { this.busy = false; }
  }

  private async connect(verified?: NxHost): Promise<void> {
    const api=this.api;
    if (!api) return;
    const epoch=++this.viewEpoch, id=this.thread?.id ?? '';
    try {
      const host=verified ?? await api.connect();
      if (epoch!==this.viewEpoch) return;
      const saved = this.computer;
      if (saved && !saved.hostId) {
        saved.hostId = host.hostId;
        ComputerVault.save(saved);
      }
      this.updateRoutes(host.hostId, api.routes);
      const scope=host.hostId+'/'+(host.accountScope ?? '');
      const same=scope===this.scope;
      if (!same) { this.thread=null; this.cursor=''; this.items=[]; this.approvals=[]; this.drafts.clear(); }
      this.scope=scope;
      this.pending=JSON.parse(Prefs.getString('send:'+scope,'null')) as PendingCommand | null;
      this.uncertain=this.pending!==null;
      const roster=await api.threads();
      const models=await api.models();
      if (epoch!==this.viewEpoch) return;
      this.threads=roster.data ?? [];
      this.nextThreads=roster.nextCursor ?? '';
      this.models=models;
      if (!same || !models.some((model: NxModel) => model.model === this.modelId)) {
        this.selectModel(models.find((model: NxModel) => !!model.isDefault) ?? models[0]);
      }
      this.online=true;
      this.notice='';
      if (same && id) await this.openThread(id,false);
    } catch (error) {
      if (epoch!==this.viewEpoch) return;
      const issue=error as NxConnectionError;
      if (issue.status===401 || issue.status===403) {
        this.online=false; this.notice='请重新配对这台电脑'; this.repairing=true; this.openSheet('pair');
      } else this.reconnect();
    }
  }
  private savePending(value: PendingCommand | null): void {
    this.pending=value;
    this.uncertain=value!==null;
    Prefs.setString('send:'+this.scope,JSON.stringify(value));
  }
  private home(): void {
    if (this.thread) this.drafts.set(this.thread.id,this.input);
    this.api?.stop();
    this.viewEpoch++;
    this.thread=null; this.items=[]; this.approvals=[]; this.turn=''; this.input=''; this.files=[];
    this.sideOpen=false;
  }
  private selectModel(model?: NxModel): void {
    if (!model) return;
    this.modelId=model.model;
    const all=model.supportedReasoningEfforts ?? [];
    this.effort=all.find(option => option.reasoningEffort===model.defaultReasoningEffort)?.reasoningEffort
      ?? all[0]?.reasoningEffort ?? '';
  }
  private efforts(): string[] {
    return (this.models.find((model: NxModel) => model.model===this.modelId)?.supportedReasoningEfforts ?? [])
      .map(choice => choice.reasoningEffort);
  }
  private modelName(): string {
    return this.models.find((model: NxModel) => model.model===this.modelId)?.displayName ?? (this.modelId || '模型');
  }
  private async moreThreads(): Promise<void> {
    if (!this.api || !this.nextThreads) return;
    try {
      const reply=await this.api.threads(this.nextThreads);
      this.nextThreads=reply.nextCursor ?? '';
      this.threads=this.threads.concat((reply.data ?? []).filter((row: NxThread) =>
        !this.threads.some((value: NxThread) => value.id===row.id)));
    } catch (error) { this.notice=this.errorMessage(error as Error); }
  }
  private async openThread(id: string, reset: boolean = true): Promise<void> {
    const api=this.api;
    if (!api) return;
    if (reset && this.thread) this.drafts.set(this.thread.id,this.input);
    const epoch=++this.viewEpoch;
    this.sideOpen=false;
    this.thread=this.threads.find((thread: NxThread) => thread.id===id) ?? {id:id};
    this.input=this.drafts.get(id) ?? (reset ? '' : this.input);
    if (reset) { this.cursor=''; this.seen=0; this.files=[]; }
    this.turn=''; this.approvals=[]; this.items=[]; this.follow=true;
    const buffer: NxEvent[]=[];
    let hydrated=false;
    try {
      api.listen(id,this.cursor,(event: NxEvent) => {
        if (epoch!==this.viewEpoch) return;
        if (event.type==='ready') { if (!this.cursor) this.cursor=event.data?.cursor ?? ''; return; }
        if (hydrated) this.receive(event);
        else buffer.push(event);
      },() => { if (epoch===this.viewEpoch) this.reconnect(); });
      const info=await api.thread(id), history=await api.history(id), turns=await api.turns(id);
      if (epoch!==this.viewEpoch) return;
      this.thread=info.thread ?? this.thread;
      this.approvals=info.pendingApprovals ?? [];
      this.nextItems=history.nextCursor ?? '';
      this.items=history.data.reverse().map(row=>row.item);
      this.turn=turns.find(turn=>['inProgress','running','active'].includes(turn.status ?? ''))?.id ?? '';
      if (reset && this.thread?.model && this.thread.model!==this.modelId)
        this.selectModel(this.models.find((model: NxModel) => model.model===this.thread?.model));
      hydrated=true;
      for (const event of buffer) {
        if (event.type!=='item/agentMessage/delta' ||
          !this.items.some((item: NxItem) => item.id===event.data?.itemId)) this.receive(event);
      }
      this.latest();
    } catch (error) { if (epoch===this.viewEpoch) this.notice=this.errorMessage(error as Error); }
  }
  private receive(event: NxEvent): void {
    if ((event.seq ?? this.seen+1)<=this.seen) return;
    this.seen=event.seq ?? this.seen;
    if (event.cursor) this.cursor=event.cursor;
    if (['account_changed','account_unavailable','runtime_disconnected','device_revoked'].includes(event.type)) {
      this.api?.stop(); this.reconnect(); return;
    }
    if (event.type==='resync_required' && this.thread) {
      this.cursor=''; this.seen=0; this.openThread(this.thread.id,false); return;
    }
    const data=event.data;
    if (!data) return;
    if ((event.type==='item/started' || event.type==='item/completed') && data.item) this.upsert(data.item);
    if (event.type==='item/agentMessage/delta' && data.itemId) {
      const row=this.items.find((item: NxItem) => item.id===data.itemId);
      this.upsert({id:data.itemId,type:'agentMessage',text:(row?.text ?? '')+(data.delta ?? '')});
    }
    if (event.type==='turn/started') this.turn=data.turn?.id ?? data.turnId ?? this.turn;
    if (event.type==='turn/completed') this.turn='';
    if (event.type==='approval_requested' && data.requestId && data.decisions) {
      const row: NxApproval = {requestId:data.requestId,decisions:data.decisions,request:data.request};
      this.approvals=this.approvals.filter((item: NxApproval)=>item.requestId!==data.requestId).concat([row]);
    }
    if (event.type==='approval_resolved') this.approvals=this.approvals.filter((item: NxApproval)=>item.requestId!==data.requestId);
    this.latest();
  }
  private upsert(row: NxItem): void {
    const items=this.items.slice(), index=items.findIndex((item: NxItem)=>item.id===row.id);
    if (index===-1) items.push(row);
    else items[index]=row;
    this.items=items;
  }
  private latest(): void {
    if (this.follow) setTimeout(() => { if (this.follow) this.scroller.scrollEdge(Edge.Bottom); },20);
  }

  private composerExpanded(): boolean {
    return this.editingMessage || !!this.input || this.files.length > 0;
  }

  private editMessage(editing: boolean): void {
    if (this.editingMessage === editing) return;
    this.getUIContext().animateTo({duration: 230, curve: curves.cubicBezierCurve(0.2, 0, 0, 1)}, () => {
      this.editingMessage = editing;
    });
  }

  private keyboardChanged(): void {
    if (!this.keyboardVisible && this.editingMessage) {
      this.editor.stopEditing();
      this.editMessage(false);
    }
  }
  private async earlier(): Promise<void> {
    if (!this.api || !this.thread || !this.nextItems) return;
    const id=this.thread.id, cursor=this.nextItems;
    this.nextItems='';
    this.follow=false;
    try {
      const page=await this.api.history(id,cursor);
      if (this.thread?.id!==id) return;
      this.items=page.data.reverse().map(row=>row.item).filter((row: NxItem)=>
        !this.items.some((item: NxItem)=>item.id===row.id)).concat(this.items);
      this.nextItems=page.nextCursor ?? '';
    } catch (error) { this.nextItems=cursor; this.notice=this.errorMessage(error as Error); }
  }

  private async newThread(): Promise<void> {
    if (!this.api || this.busy || this.uncertain) return;
    this.busy=true;
    const id=util.generateRandomUUID();
    this.savePending({id:id,thread:'',operation:'thread.create'});
    try {
      const reply=await this.api.command('thread.create',id,'',{model:this.modelId || undefined});
      const created=reply.result?.thread;
      if (created) {
        this.savePending(null);
        this.threads=[created].concat(this.threads);
        await this.openThread(created.id);
      }
    } catch (error) { this.commandFailed(error as Error); }
    finally { this.busy=false; }
  }
  private commandFailed(error: Error): void {
    if (error instanceof NxConnectionError && error.status < 500) this.savePending(null);
    this.notice=this.uncertain ? '发送结果待确认' : this.errorMessage(error);
  }
  private async send(): Promise<void> {
    const value=this.input.trim(), files=this.files.slice();
    if (this.busy || this.uncertain || !this.api || !this.online || (!value && !files.length)) return;
    if (!this.thread) {
      await this.newThread();
      if (!this.thread) { this.input=value; return; }
    }
    const thread=this.thread.id, id=util.generateRandomUUID(), scope=this.scope;
    const operation=this.turn?'turn.steer':'turn.start';
    const input: NxContent[]=value ? [{type:'text',text:value}] : [];
    const payload: NxCommandPayload={input:input,attachmentIds:files.map((file: NxFile)=>file.id)};
    if (this.turn) payload.expectedTurnId=this.turn;
    else {
      if (this.modelId) payload.model=this.modelId;
      if (this.effort) payload.effort=this.effort;
    }
    this.busy=true;
    this.savePending({id:id,thread:thread,operation:operation});
    try {
      const reply=await this.api.command(operation,id,thread,payload);
      if (scope!==this.scope) return;
      if (reply.state==='acknowledged') {
        this.savePending(null);
        this.turn=reply.result?.turn?.id ?? reply.result?.turnId ?? this.turn;
        this.drafts.delete(thread);
        if(this.thread?.id===thread){this.input=''; this.files=[];}
      } else if (reply.state==='rejected') this.savePending(null);
    } catch (error) { if(scope===this.scope) this.commandFailed(error as Error); }
    finally { this.busy=false; }
  }
  private async reconcile(): Promise<void> {
    const pending=this.pending, scope=this.scope;
    if (!this.api || !pending) return;
    try {
      const reply=await this.api.receipt(pending.id);
      if (scope!==this.scope || this.pending?.id!==pending.id) return;
      if (reply.state==='acknowledged' || reply.state==='rejected') {
        this.savePending(null);
        this.notice=reply.state==='acknowledged'?'':'电脑未接受此操作';
        if (reply.state==='acknowledged') {
          const next=reply.result?.thread?.id ?? pending.thread;
          if (next){this.input=''; this.drafts.delete(next); await this.openThread(next);}
        }
      }
    } catch (error) { this.notice=this.errorMessage(error as Error); }
  }
  private async stopTurn(): Promise<void> {
    if (!this.api || !this.thread || !this.turn) return;
    try { await this.api.command('turn.interrupt',util.generateRandomUUID(),this.thread.id,{turnId:this.turn}); }
    catch (error) { this.notice=this.errorMessage(error as Error); }
  }
  private async decide(approval: NxApproval, choice: string): Promise<void> {
    if (!this.api || !this.thread || approval.state==='response_written') return;
    try {
      const reply=await this.api.command('approval.respond',util.generateRandomUUID(),this.thread.id,
        {requestId:approval.requestId,decision:choice});
      if (reply.state==='response_written') {
        const update: NxApproval={requestId:approval.requestId,decisions:approval.decisions,
          request:approval.request,state:'response_written'};
        this.approvals=this.approvals.map((row: NxApproval)=>row.requestId===update.requestId?update:row);
      }
    } catch (error) { this.notice=this.errorMessage(error as Error); }
  }
  private async attachment(kind: string): Promise<void> {
    const api=this.api;
    if (!api || !this.online) return;
    if (!this.thread) await this.newThread();
    const thread=this.thread?.id;
    if (!thread) return;
    const context=this.getUIContext().getHostContext() as common.UIAbilityContext;
    try {
      let uri='';
      if (kind==='photos') {
        const settings=new photoAccessHelper.PhotoSelectOptions();
        settings.MIMEType=photoAccessHelper.PhotoViewMIMETypes.IMAGE_TYPE;
        settings.maxSelectNumber=1;
        uri=(await new photoAccessHelper.PhotoViewPicker().select(settings)).photoUris[0] ?? '';
      } else if (kind==='camera') {
        uri=(await cameraPicker.pick(context,[cameraPicker.PickerMediaType.PHOTO],
          {cameraPosition:camera.CameraPosition.CAMERA_POSITION_BACK})).resultUri;
      } else uri=(await new picker.DocumentViewPicker(context).select())[0] ?? '';
      this.sheetOpen=false;
      if (!uri) return;
      const file=fileIo.openSync(uri,fileIo.OpenMode.READ_ONLY);
      try {
        const size=fileIo.statSync(file.fd).size;
        if (size<=0 || size>24*1024*1024) { this.notice='文件须小于 24 MB'; return; }
        const bytes=new ArrayBuffer(size);
        if (fileIo.readSync(file.fd,bytes)!==size) throw new Error('文件读取不完整');
        const part=decodeURIComponent(uri.split('/').pop() ?? '附件');
        const reply=await api.upload(part.includes('.') || kind==='files'?part:'图片.jpg',bytes);
        if (this.thread?.id===thread && reply.attachment) this.files=this.files.concat([reply.attachment]);
      } finally { fileIo.closeSync(file); }
    } catch (error) { this.notice=this.errorMessage(error as Error); }
  }

  @Builder
  private icon(symbol: Resource,label: string,call: () => void) {
    Button() { if (label==='停止') { Text('■').fontSize(15).fontColor(this.colors().text) } else { SymbolGlyph(symbol).fontSize(17).fontColor([this.colors().text]) } }
      .width(42).height(42).type(ButtonType.Circle).backgroundColor(this.colors().surface)
      .accessibilityText(label).onClick(call)
  }
  @Builder
  private header() {
    Row({space:10}) {
      this.icon($r('sys.symbol.line_3_horizontal'),'会话',() => {
        if(this.wide) this.home(); else this.sideOpen=!this.sideOpen;
      })
      Column({space:3}) {
        Text(this.thread ? titleOf(this.thread) : 'ChatGPT Remote').fontSize(16).fontWeight(FontWeight.Medium)
          .fontColor(this.colors().text).maxLines(1).textOverflow({overflow:TextOverflow.Ellipsis})
        if (this.computer) Text(this.online ? routeName(this.computer.mode) : '未连接')
          .fontSize(11).fontColor(this.online?this.colors().accent:this.colors().textSub)
      }.layoutWeight(1).alignItems(HorizontalAlign.Start)
      this.icon($r('sys.symbol.plus'),'新对话',() => this.newThread())
    }.width('100%').padding({left:14,right:14,top:8,bottom:8}).backgroundColor(this.colors().bar)
  }
  @Builder
  private deviceCard() {
    Button() {
      Row({space:12}) {
        SymbolGlyph($r('sys.symbol.qrcode')).fontSize(22).fontColor([this.colors().accent])
        Column({space:4}) {
          Text(this.computer?'电脑连接':'连接电脑').fontSize(17).fontWeight(FontWeight.Medium).fontColor(this.colors().text)
          Text(this.computer?routeName(this.computer.mode):'扫描 ChatGPTnx 的配对二维码')
            .fontSize(12).fontColor(this.colors().textSub)
        }.layoutWeight(1).alignItems(HorizontalAlign.Start)
        SymbolGlyph($r('sys.symbol.chevron_right')).fontSize(13).fontColor([this.colors().textSub])
      }.padding(16)
    }.type(ButtonType.Normal).borderRadius(20).width('100%').backgroundColor(this.colors().surface)
      .onClick(() => {this.openSheet('pair');})
  }
  @Builder
  private roster(full: boolean) {
    Column({space:9}) {
      this.deviceCard()
      if (this.threads.length) {
        Text(full?'会话':'最近会话').fontSize(13).fontColor(this.colors().textSub)
        List({space:5}) {
          ForEach(full?this.threads:this.threads.slice(0,4),(row: NxThread) => {
            ListItem() {
              Button(titleOf(row)).width('100%').height(44).fontSize(14).fontColor(this.colors().text)
                .backgroundColor(this.thread?.id===row.id?this.colors().accentSoft:this.colors().surface)
                .onClick(() => this.openThread(row.id))
            }
          },(row: NxThread)=>row.id)
          if (full && this.nextThreads) {
            ListItem() {
              Button('更多会话').width('100%').fontColor(this.colors().accent).backgroundColor(Color.Transparent)
                .onClick(() => this.moreThreads())
            }
          }
        }.scrollBar(BarState.Off).width('100%')
        if (!full && !this.wide) Button('查看全部').fontColor(this.colors().accent).backgroundColor(Color.Transparent)
          .onClick(() => {this.sideOpen=true;})
      }
    }.padding(16).width('100%').alignItems(HorizontalAlign.Start)
  }
  @Builder
  private approvalCard(info: NxApproval) {
    Column({space:7}) {
      Text(info.state==='response_written'?'等待电脑确认':'需要确认').fontSize(14)
        .fontWeight(FontWeight.Medium).fontColor(this.colors().text)
      if (info.request?.reason) Text(info.request?.reason).fontSize(13).fontColor(this.colors().textSub)
      if (info.request?.command) Text(info.request?.command).fontSize(12).copyOption(CopyOptions.LocalDevice)
        .fontColor(this.colors().text)
      Row({space:8}) {
        ForEach(info.decisions,(choice: string) => {
          Button(choice==='accept'?'允许这次':choice==='decline'?'拒绝':choice==='cancel'?'取消':choice)
            .height(32).fontSize(12).backgroundColor(this.colors().surfaceHi).fontColor(this.colors().text)
            .enabled(info.state!=='response_written').onClick(() => this.decide(info,choice))
        },(choice: string)=>choice)
      }
    }.width('100%').padding(12).backgroundColor(this.colors().surface).borderRadius(16).alignItems(HorizontalAlign.Start)
  }
  @Builder
  private transcript() {
    List({space:14,scroller:this.scroller}) {
      if (this.nextItems) {
        ListItem() { Button('更早消息').height(32).backgroundColor(this.colors().surface)
          .fontColor(this.colors().textSub).onClick(() => this.earlier()) }
      }
      ForEach(this.items,(item: NxItem) => {
        ListItem() {
          if (messageOf(item)) {
            Row() {
              if (item.type==='userMessage') Blank()
              Text(messageOf(item)).fontSize(item.type==='commandExecution'?13:16)
                .fontColor(this.colors().text).lineHeight(24).copyOption(CopyOptions.LocalDevice)
                .padding(item.type==='userMessage'||item.type==='commandExecution'?12:2).borderRadius(16)
                .constraintSize({maxWidth:item.type==='userMessage'?'84%':'100%'})
                .backgroundColor(item.type==='userMessage'?this.colors().bubbleUser:
                  item.type==='commandExecution'?this.colors().surface:Color.Transparent)
            }.width('100%')
          }
        }
      },(item: NxItem)=>item.id+'/'+(item.text?.length ?? 0))
      ForEach(this.approvals,(info: NxApproval) => {ListItem(){this.approvalCard(info)}},
        (info: NxApproval)=>info.requestId+'/'+(info.state ?? ''))
    }.width('100%').constraintSize({maxWidth:820}).layoutWeight(1).scrollBar(BarState.Off).padding({left:16,right:16,top:8,bottom:8})
      .onReachEnd(() => {this.follow=true;}).onScroll((offset: number) => {if(offset<0)this.follow=false;})
  }
  @Builder
  private composer() {
    Column({space:4}) {
      if (this.files.length) {
        Row({space:6}) {
          ForEach(this.files,(file: NxFile) => {
            Button(file.name+' ×').height(28).fontSize(11).fontColor(this.colors().text)
              .backgroundColor(this.colors().surface).onClick(() => {
                this.files=this.files.filter((row: NxFile)=>row.id!==file.id);
              })
          },(file: NxFile)=>file.id)
        }
      }
      Stack({alignContent:Alignment.TopStart}) {
        Column() {
          Blank().height(this.composerExpanded() ? 66 : 0)
          Row({space:5}) {
            this.icon($r('sys.symbol.plus'),'添加附件',() => {this.openSheet('attachments');})
            Button(this.modelName()+(this.effort?'  ·  '+effortName(this.effort):'')).height(34).fontSize(12)
              .backgroundColor(Color.Transparent).fontColor(this.colors().textSub)
              .opacity(this.composerExpanded() ? 1 : 0)
              .accessibilityLevel(this.composerExpanded() ? 'auto' : 'no')
              .enabled(this.composerExpanded() && this.models.length>0).onClick(() => {this.openSheet('model');})
            Blank()
            this.icon($r('sys.symbol.arrow_up'),
              this.turn && !this.input?'停止':'发送',() => {
                if(this.turn && !this.input && !this.files.length)this.stopTurn(); else this.send();
              })
          }.width('100%').height(44)
        }.width('100%')
        Column() {
          TextArea({text:this.input,placeholder:'输入消息…',controller:this.editor})
            .id('message-editor').width('100%').height(this.composerExpanded() ? 66 : 44)
            .fontSize(15).lineHeight(21).padding({left:0,right:0,top:11,bottom:6})
            .fontColor(this.colors().text).placeholderColor(this.colors().textSub).backgroundColor(Color.Transparent)
            .onFocus(() => this.editMessage(true)).onBlur(() => this.editMessage(false))
            .onEditChange((editing: boolean) => this.editMessage(editing))
            .onChange((value: string) => {this.input=value;})
        }.width('100%').padding({left:this.composerExpanded() ? 13 : 50,right:this.composerExpanded() ? 13 : 50})
          .hitTestBehavior(HitTestMode.Transparent)
      }.padding(5).backgroundColor(this.colors().surface).borderRadius(this.composerExpanded() ? 24 : 27)
        .width('100%')
    }.padding({left:14,right:14,bottom:6}).width('100%').constraintSize({maxWidth:820}).alignItems(HorizontalAlign.Start)
  }
  @Builder
  private pairSheet() {
    Column({space:10}) {
      if (this.computer) {
        Row({space:6}) {
          ForEach(ROUTE_MODES, (mode: string) => {
            Button(routeName(mode)).layoutWeight(1).height(42)
              .fontSize(14).borderRadius(15).fontColor(this.computer?.mode === mode ? this.colors().accent : this.colors().text)
              .backgroundColor(this.computer?.mode === mode ? this.colors().accentSoft : this.colors().surface)
              .enabled(!this.busy && (this.computer?.mode === mode ||
                this.routes.some((value: ConnectionRoute) => value.mode === mode)))
              .accessibilityDescription(this.computer?.mode === mode ? '当前线路' : '')
              .onClick(() => this.switchRoute(mode))
          })
        }.width('100%')
      }
      if (!this.computer || this.repairing) {
        Button('扫码配对').width('100%').height(46).backgroundColor(this.colors().accent)
          .enabled(!this.busy).onClick(() => this.scan())
        TextInput({text:this.pairText,placeholder:'粘贴配对链接'}).height(46)
          .backgroundColor(this.colors().surface).fontColor(this.colors().text).onChange((value: string)=>{this.pairText=value;})
        Button(this.busy?'正在连接…':'连接').width('100%').fontColor(this.colors().text)
          .backgroundColor(this.colors().surface).enabled(!this.busy && !!this.pairText.trim()).onClick(() => this.pair())
      }
      if (this.routeNotice || this.notice) Text(this.routeNotice || this.notice).fontSize(13).fontColor(this.colors().textSub)
      if (this.computer) {
        Button('移除此配对').enabled(!this.busy).backgroundColor(Color.Transparent).fontColor(this.colors().danger)
          .onClick(() => {
            if (this.computer?.hostId) Prefs.setString('routes:' + this.computer.hostId, '[]');
            clearTimeout(this.retry);
            ComputerVault.clear(); this.home(); this.api=null; this.computer=null; this.online=false;
            this.routes=[]; this.routeNotice=''; this.repairing=false; this.notice=''; this.pairText='';
            this.threads=[]; this.models=[];
          })
      }
    }.padding(20).width('100%').backgroundColor(this.colors().bg)
  }
  @Builder
  private modelSheet() {
    Column({space:10}) {
      List({space:4}) {
        ForEach(this.models,(model: NxModel) => {
          ListItem(){ Button(model.displayName||model.model).width('100%').height(42).fontColor(this.colors().text)
            .backgroundColor(this.modelId===model.model?this.colors().accentSoft:this.colors().surface)
            .onClick(() => this.selectModel(model)) }
        },(model: NxModel)=>model.model)
      }.constraintSize({maxHeight:210}).scrollBar(BarState.Off).width('100%')
      if (this.efforts().length) {
        Row() {
          Text('思考强度').fontSize(13).fontColor(this.colors().textSub).layoutWeight(1)
          Text(effortName(this.effort)).fontSize(15).fontColor(this.colors().accent)
        }.width('100%')
        if (this.efforts().length>1) {
          Slider({value:Math.max(0,this.efforts().indexOf(this.effort)),min:0,max:this.efforts().length-1,
            step:1,style:SliderStyle.OutSet}).trackThickness(21).blockSize({width:26,height:26}).showSteps(true)
            .blockColor(Color.White).trackColor(this.colors().stroke).selectedColor(this.colors().accent)
            .onChange((value: number)=>{this.effort=this.efforts()[Math.round(value)] ?? this.effort;})
        }
      }
    }.padding(20).backgroundColor(this.colors().bg).width('100%')
  }
  @Builder
  private attachments() {
    Column({space:9}) {
      Button('拍照').width('100%').fontColor(this.colors().text).backgroundColor(this.colors().surface)
        .onClick(() => this.attachment('camera'))
      Button('照片').width('100%').fontColor(this.colors().text).backgroundColor(this.colors().surface)
        .onClick(() => this.attachment('photos'))
      Button('文件').width('100%').fontColor(this.colors().text).backgroundColor(this.colors().surface)
        .onClick(() => this.attachment('files'))
    }.padding(20).backgroundColor(this.colors().bg).width('100%')
  }

  private openSheet(kind: string): void {
    this.sheetKind=kind;
    this.sheetOpen=true;
    if (kind === 'pair') this.refreshRoutes();
  }
  @Builder
  private activeSheet() {
    if(this.sheetKind==='pair') this.pairSheet()
    else if(this.sheetKind==='model') this.modelSheet()
    else this.attachments()
  }
  build() {
    Stack({alignContent:Alignment.TopStart}) {
      Row() {
        if (this.wide && this.online) {
          Column(){this.roster(true)}.width(264).height('100%').padding({top:this.layoutTop})
            .backgroundColor(this.colors().surface)
        }
        Column() {
          this.header()
          if (this.notice || this.uncertain) {
            Row({space:8}) {
              Text(this.uncertain?'发送结果待确认':this.notice).fontSize(12).fontColor(this.colors().textSub).layoutWeight(1)
              if(this.uncertain) Button('核对状态').fontSize(12).height(28).onClick(() => this.reconcile())
            }.width('100%').padding({left:16,right:16})
          }
          if (this.thread) this.transcript()
          else Scroll(){this.roster(false)}.width('100%').layoutWeight(1).scrollBar(BarState.Off)
          if (this.online) this.composer()
        }.layoutWeight(1).height('100%').padding({top:this.layoutTop,bottom:this.layoutBottom})
      }.width('100%').height('100%')
      if (this.sideOpen && !this.wide) {
        Row() {
          Column(){
            Row(){
              this.icon($r('sys.symbol.house'),'首页',() => this.home())
              Blank()
              this.icon($r('sys.symbol.plus'),'新对话',() => this.newThread())
            }.padding({left:14,right:14}).width('100%')
            this.roster(true)
          }.width('81%').constraintSize({maxWidth:340}).height('100%').padding({top:this.layoutTop,bottom:this.layoutBottom})
            .backgroundColor(this.colors().bg).borderRadius({topRight:24,bottomRight:24})
            .transition(TransitionEffect.translate({x:-260}).animation({duration:220,curve:Curve.EaseOut}))
          Blank().height('100%').layoutWeight(1).onClick(() => {this.sideOpen=false;})
        }.width('100%').height('100%').backgroundColor('#55000000')
      }
    }.width('100%').height('100%').backgroundColor(this.colors().bg)
      .onAreaChange((_old: Area,area: Area)=>{
        const wide = Number(area.width) >= 690;
        if (wide !== this.wide) this.wide = wide;
      })
      .bindSheet($$this.sheetOpen,this.activeSheet(),{height:SheetSize.FIT_CONTENT,title:{title:this.sheetKind==='pair'?'连接电脑':this.sheetKind==='model'?'模型设置':'添加附件'}})
  }
}
