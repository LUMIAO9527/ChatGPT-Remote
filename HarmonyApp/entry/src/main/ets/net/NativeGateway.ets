import { http } from '@kit.NetworkKit';
import { util, url } from '@kit.ArkTS';

export interface PairTarget {
  origin: string;
  ticket: string;
  mode: string;
  route: string;
  ca: string;
}

export interface SavedComputer {
  origin: string;
  mode: string;
  route: string;
  ca: string;
  token: string;
  name: string;
}

export interface NxHost {
  hostId: string;
  accountScope?: string;
  status: string;
}

export interface NxThread {
  id: string;
  name?: string;
  preview?: string;
  cwd?: string;
  updatedAt?: number;
  model?: string;
  status?: NxThreadState;
}

interface NxThreadState {
  type: string;
}

export interface NxEffort {
  reasoningEffort: string;
}

export interface NxModel {
  model: string;
  displayName?: string;
  isDefault?: boolean;
  defaultReasoningEffort?: string;
  supportedReasoningEfforts?: NxEffort[];
}

export interface NxContent {
  type: string;
  text?: string;
  path?: string;
}

export interface NxItem {
  id: string;
  type: string;
  text?: string;
  content?: NxContent[];
  command?: string;
  aggregatedOutput?: string;
  status?: string;
}

export interface NxItemRow {
  turnId: string;
  item: NxItem;
}

export interface NxApproval {
  requestId: string;
  state?: string;
  decisions: string[];
  request?: NxApprovalDetails;
}

interface NxApprovalDetails {
  reason?: string;
  command?: string;
  cwd?: string;
}

interface NxTurn {
  id: string;
  status?: string;
}

export interface NxEventData {
  cursor?: string;
  item?: NxItem;
  itemId?: string;
  turnId?: string;
  turn?: NxTurn;
  delta?: string;
  requestId?: string;
  request?: NxApprovalDetails;
  decisions?: string[];
}

export interface NxEvent {
  type: string;
  threadId?: string;
  cursor?: string;
  seq?: number;
  terminal?: boolean;
  data?: NxEventData;
}

export interface NxCommandPayload {
  input?: NxContent[];
  attachmentIds?: string[];
  model?: string;
  effort?: string;
  expectedTurnId?: string;
  turnId?: string;
  requestId?: string;
  decision?: string;
}

interface NxCommand {
  commandId: string;
  hostId: string;
  accountScope: string;
  threadId?: string;
  operation: string;
  payload: NxCommandPayload;
}

interface NxPairBody {
  ticket: string;
  name: string;
}

export interface NxFile {
  id: string;
  name: string;
}

interface NxReceiptResult {
  thread?: NxThread;
  turn?: NxTurn;
  turnId?: string;
}

export interface NxReply {
  ok?: boolean;
  code?: string;
  token?: string;
  hosts?: NxHost[];
  thread?: NxThread;
  pendingApprovals?: NxApproval[];
  data?: NxThread[];
  nextCursor?: string;
  state?: string;
  result?: NxReceiptResult;
  attachment?: NxFile;
}

interface NxModelPage {
  data: NxModel[];
  nextCursor?: string;
}

interface NxHistoryPage {
  data: NxItemRow[];
  nextCursor?: string;
}

export class NxConnectionError extends Error {
  status: number;
  constructor(code: string, status: number) {
    super(code);
    this.status = status;
  }
}

export class NativeGateway {
  private computer: SavedComputer;
  private host: NxHost | null = null;
  private stream: http.HttpRequest | null = null;

  constructor(computer: SavedComputer) {
    this.computer = computer;
  }

  static parsePair(value: string): PairTarget {
    const parsed = url.URL.parseURL(value.trim());
    if (parsed.protocol !== 'https:' || !parsed.hostname || parsed.username || parsed.password
      || (parsed.pathname !== '/' && parsed.pathname !== '/native.html')) {
      throw new Error('请输入 ChatGPTnx 提供的 HTTPS 配对链接');
    }
    const ticket = parsed.params.get('pair') ?? '';
    if (!/^[A-Za-z0-9_-]{24,160}$/.test(ticket)) {
      throw new Error('链接里没有有效配对码');
    }
    const mode = parsed.params.get('mode') ?? 'tailscale';
    const route = parsed.params.get('route') ?? '';
    const ca = parsed.params.get('ca') ?? '';
    if (!['tailscale','wifi','relay'].includes(mode) ||
      (route.length > 0 && (mode !== 'relay' || !/^[a-f0-9]{32}$/.test(route))) ||
      (ca.length > 0 && (!/^[A-Za-z0-9_-]{64,2000}$/.test(ca) || mode === 'tailscale')) ||
      (mode === 'wifi' && ca.length === 0)) {
      throw new Error('配对链接的连接方式无效');
    }
    return { origin: parsed.origin, ticket: ticket, mode: mode, route: route, ca: ca };
  }

  static async pair(target: PairTarget, name: string): Promise<SavedComputer> {
    const computer: SavedComputer = {
      origin: target.origin, mode: target.mode, route: target.route, ca: target.ca, token: '', name: name
    };
    const client = new NativeGateway(computer);
    const body: NxPairBody = { ticket: target.ticket, name: name };
    const reply = await client.request('/v1/pair', http.RequestMethod.POST, JSON.stringify(body));
    if (!reply.token) throw new Error('电脑没有返回设备凭据');
    computer.token = reply.token;
    return computer;
  }

  private options(method: http.RequestMethod, data?: string | ArrayBuffer): http.HttpRequestOptions {
    const header: Record<string,string> = { 'Accept': 'application/json' };
    if (this.computer.route) {
      header['X-Dsh-Target'] = this.computer.route;
      if (this.computer.token) header['X-Dsh-Device-Cookie'] = 'nx-device=' + this.computer.token;
    } else if (this.computer.token) {
      header['Authorization'] = 'Bearer ' + this.computer.token;
    }
    if (data !== undefined) {
      header['Content-Type'] = typeof data === 'string' ? 'application/json' : 'application/octet-stream';
    }
    const options: http.HttpRequestOptions = {
      method: method, header: header, expectDataType: http.HttpDataType.STRING,
      connectTimeout: 8000, readTimeout: 60000, usingCache: false
    };
    if (data !== undefined) options.extraData = data;
    if (this.computer.ca) {
      let encoded = this.computer.ca.replace(/-/g,'+').replace(/_/g,'/');
      while (encoded.length % 4) encoded += '=';
      const lines = encoded.match(/.{1,64}/g) ?? [];
      options.caData = '-----BEGIN CERTIFICATE-----\n' + lines.join('\n') + '\n-----END CERTIFICATE-----\n';
    }
    return options;
  }

  private scoped(path: string): string {
    if (!this.host?.accountScope) throw new Error('电脑账号暂不可用');
    return path + (path.includes('?') ? '&' : '?') + 'hostId=' + encodeURIComponent(this.host.hostId)
      + '&accountScope=' + encodeURIComponent(this.host.accountScope);
  }

  async request(path: string, method: http.RequestMethod = http.RequestMethod.GET,
    data?: string | ArrayBuffer): Promise<NxReply> {
    const request = http.createHttp();
    try {
      const response = await request.request(this.computer.origin + path, this.options(method, data));
      const raw = response.result instanceof ArrayBuffer ? util.TextDecoder.create('utf-8').decodeToString(new Uint8Array(response.result)) : String(response.result);
      const value = JSON.parse(raw) as NxReply;
      if (response.responseCode >= 400 || value.ok === false) {
        throw new NxConnectionError(value.code ?? 'request_failed',response.responseCode);
      }
      return value;
    } finally {
      request.destroy();
    }
  }

  async connect(): Promise<NxHost> {
    const reply = await this.request('/v1/hosts');
    const chosen = reply.hosts?.[0];
    if (!chosen || chosen.status !== 'connected' || !chosen.accountScope) throw new Error('电脑端 ChatGPT 尚未连接');
    this.host = chosen;
    return chosen;
  }

  threads(cursor: string = ''): Promise<NxReply> {
    return this.request(this.scoped('/v1/threads?limit=30' + (cursor ? '&cursor=' + encodeURIComponent(cursor) : '')));
  }

  async models(): Promise<NxModel[]> {
    const models: NxModel[] = [];
    let cursor = '';
    do {
      const path = '/v1/models?limit=50' + (cursor ? '&cursor=' + encodeURIComponent(cursor) : '');
      const reply = await this.request(this.scoped(path)) as Object as NxModelPage;
      models.push(...reply.data);
      cursor = reply.nextCursor ?? '';
    } while (cursor && models.length < 300);
    return models;
  }

  thread(id: string): Promise<NxReply> {
    return this.request(this.scoped('/v1/threads/' + encodeURIComponent(id)));
  }

  async history(id: string, cursor: string = ''): Promise<NxHistoryPage> {
    const path = '/v1/threads/' + encodeURIComponent(id) + '/items?sortDirection=desc&limit=40'
      + (cursor ? '&cursor=' + encodeURIComponent(cursor) : '');
    return await this.request(this.scoped(path)) as Object as NxHistoryPage;
  }

  async turns(id: string): Promise<NxTurn[]> {
    const path = '/v1/threads/' + encodeURIComponent(id) + '/turns?sortDirection=desc&limit=3';
    const result = await this.request(this.scoped(path));
    return (result.data ?? []) as Object as NxTurn[];
  }

  upload(name: string, bytes: ArrayBuffer): Promise<NxReply> {
    return this.request(this.scoped('/v1/uploads?name=' + encodeURIComponent(name)),http.RequestMethod.POST,bytes);
  }

  command(operation: string, id: string, threadId: string, payload: NxCommandPayload): Promise<NxReply> {
    if (!this.host?.accountScope) throw new Error('电脑账号暂不可用');
    const body: NxCommand = {
      commandId: id, hostId: this.host.hostId, accountScope: this.host.accountScope,
      operation: operation, payload: payload
    };
    if (threadId) body.threadId = threadId;
    return this.request('/v1/commands',http.RequestMethod.POST,JSON.stringify(body));
  }

  receipt(commandId: string): Promise<NxReply> {
    return this.request(this.scoped('/v1/commands/' + encodeURIComponent(commandId)));
  }

  listen(threadId: string, after: string, handle: (event: NxEvent) => void, closed: () => void): void {
    this.stop();
    const request = http.createHttp();
    this.stream = request;
    const options = this.options(http.RequestMethod.GET);
    if (options.header) (options.header as Record<string,string>)['Accept'] = 'text/event-stream';
    if (after && options.header) (options.header as Record<string,string>)['Last-Event-ID'] = after;
    const endpoint = this.scoped('/v1/events?threadIds=' + encodeURIComponent(threadId));
    const decoder = util.TextDecoder.create('utf-8');
    let pending = '';
    request.on('dataReceive',(chunk: ArrayBuffer) => {
      if (this.stream !== request) return;
      pending += decoder.decodeToString(new Uint8Array(chunk),{ stream: true });
      let newline = pending.indexOf('\n');
      while (newline >= 0) {
        const line = pending.substring(0,newline).trimEnd();
        pending = pending.substring(newline+1);
        if (line.startsWith('data: ')) {
          try { handle(JSON.parse(line.substring(6)) as NxEvent); } catch (_) {}
        }
        newline = pending.indexOf('\n');
      }
      if (pending.length > 2 * 1024 * 1024) finish();
    });
    const finish = (): void => {
      if (this.stream !== request) return;
      this.stop();
      closed();
    };
    request.on('dataEnd',finish);
    request.requestInStream(this.computer.origin+endpoint,options).then((status: number) => {
      if (status >= 400) finish();
    }).catch(() => finish());
  }

  stop(): void {
    const current = this.stream;
    this.stream = null;
    current?.destroy();
  }
}
