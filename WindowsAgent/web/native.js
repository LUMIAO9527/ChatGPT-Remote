/* Native mobile client: scoped HTTP commands and authenticated fetch/SSE.
 * No UI automation fallback, raw HTML rendering, remote assets, or API keys.
 */
(function () {
  'use strict';
  const ICONS = {
    menu:'<path d="M4 8h16M4 16h10"/>', close:'<path d="m6 6 12 12M18 6 6 18"/>',
    more:'<circle cx="12" cy="5" r="1.5" fill="currentColor"/><circle cx="12" cy="12" r="1.5" fill="currentColor"/><circle cx="12" cy="19" r="1.5" fill="currentColor"/>',
    compose:'<path d="M12 4H6a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-6M16 3l5 5-9 9-5 1 1-5Z"/>',
    monitor:'<rect x="3" y="4" width="18" height="12" rx="2"/><path d="M8 21h8m-4-5v5"/>',
    phone:'<rect x="6" y="2" width="12" height="20" rx="3"/><path d="M10 18h4"/>',
    link:'<path d="m9 15 6-6M8 12l-2 2a3 3 0 0 0 4 4l2-2m0-8 2-2a3 3 0 0 1 4 4l-2 2"/>',
    arrowUp:'<path d="M12 19V5m-6 6 6-6 6 6"/>', arrowDown:'<path d="M12 5v14m-6-6 6 6 6-6"/>',
    arrowRight:'<path d="M5 12h14m-6-6 6 6-6 6"/>',chevronDown:'<path d="m6 9 6 6 6-6"/>',
    plus:'<path d="M12 5v14M5 12h14"/>',stop:'<rect x="6" y="6" width="12" height="12" rx="2" fill="currentColor" stroke="none"/>',
    search:'<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 4 4"/>',
    history:'<path d="M3 11a9 9 0 1 1 2.7 7M3 4v7h7m2-4v5l3 2"/>',
    folder:'<path d="M3 7V5a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2Z"/>',
    spark:'<path d="m12 2 2.8 7.2L22 12l-7.2 2.8L12 22l-2.8-7.2L2 12l7.2-2.8Z"/>',
    settings:'<path d="m9 3-1 3-3 1v4l-2 1 2 2v3l3 1 1 3h6l1-3 3-1v-3l2-2-2-1V7l-3-1-1-3Z"/><circle cx="12" cy="12" r="3"/>',
    sun:'<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.4 1.4m11.2 11.2L19 19M5 19l1.4-1.4M17.6 6.4 19 5"/>',
    check:'<path d="m5 12 4 4L19 6"/>',copy:'<rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V4H4v12h4"/>',
    shield:'<path d="m12 3 8 3v6c0 4-5 7-8 9-3-2-8-5-8-9V6Z"/><path d="m8 12 3 3 5-6"/>',
    sliders:'<path d="M6 4v4m0 4v8M12 4v8m0 4v4M18 4v2m0 4v10M3 8h6m0 8h6m0-6h6"/>',
    code:'<path d="m8 6-6 6 6 6m8-12 6 6-6 6m-3-15-2 18"/>',
    camera:'<path d="M4 6h4l2-3h4l2 3h4a1 1 0 0 1 1 1v12H3V7a1 1 0 0 1 1-1Z"/><circle cx="12" cy="12" r="3.5"/>',
    image:'<rect x="3" y="3" width="18" height="18" rx="3"/><path d="m4 17 5-5 4 4 3-3 5 5"/><circle cx="15.5" cy="8.5" r="1.5"/>',
    paperclip:'<path d="m8 13 7-7a3 3 0 0 1 4 4L9 20a5 5 0 0 1-7-7L13 2"/>',
    refresh:'<path d="M20 11a8 8 0 0 0-14-5L3 9m0-6v6h6m-5 4a8 8 0 0 0 14 5l3-3m0 6v-6h-6"/>'
  };
  const $ = id => document.getElementById(id);
  const text = value => typeof value === 'string' ? value : '';
  const STORAGE = 'cgr.native.device.v1';
  const PREFS = 'cgr.mobile.theme.v1';
  const storeGet = key => {try {return localStorage.getItem(key);} catch (_) {return null;}};
  const storeSet = (key,value) => {try {localStorage.setItem(key,value);} catch (_) {}};
  const storeRemove = key => {try {localStorage.removeItem(key);} catch (_) {}};
  const sleep = ms => new Promise(resolve => setTimeout(resolve,ms));
  function node(tag, className, content) {
    const value=document.createElement(tag);if(className)value.className=className;
    if(content !== undefined)value.textContent=String(content);return value;
  }
  function icon(name) {
    const span=node('span');span.innerHTML='<svg class="m-icon" viewBox="0 0 24 24" aria-hidden="true">'+(ICONS[name]||ICONS.spark)+'</svg>';
    return span.firstElementChild;
  }
  function fillIcons(root=document) {root.querySelectorAll('[data-icon]').forEach(element=>element.replaceChildren(icon(element.dataset.icon)));}
  function button(label, className, action) {const el=node('button',className,label);el.type='button';if(action)el.addEventListener('click',action);return el;}
  function safeLink(value) {try {if(!/^(https?:|mailto:)/i.test(value))return null;const url=new URL(value);return ['https:','http:','mailto:'].includes(url.protocol)?url.href:null;}catch(_){return null;}}
  function inlineMarkdown(parent,value) {
    const expression=/(`([^`\n]+)`|\*\*([^*\n]+)\*\*|\[([^\]\n]+)\]\(([^\s)]+)\))/g;
    let last=0,match;while((match=expression.exec(value))) {
      parent.append(document.createTextNode(value.slice(last,match.index)));
      if(match[2])parent.append(node('code','',match[2]));
      else if(match[3])parent.append(node('strong','',match[3]));
      else {const url=safeLink(match[5]);if(url){const a=node('a','',match[4]);a.href=url;a.target='_blank';a.rel='noopener noreferrer';parent.append(a);}else parent.append(document.createTextNode(match[4]));}
      last=expression.lastIndex;
    }parent.append(document.createTextNode(value.slice(last)));
  }
  function renderMarkdown(parent,value,onCopy=()=>{}) {
    parent.replaceChildren();const lines=String(value||'').replace(/\r\n/g,'\n').split('\n');
    const cells=line=>line.trim().replace(/^\||\|$/g,'').split('|').map(x=>x.trim()).slice(0,20);
    for(let i=0;i<lines.length;) {
      const line=lines[i];if(!line.trim()){i++;continue;}
      const fence=line.match(/^\s*```([^`]*)$/);
      if(fence){let code=[];i++;while(i<lines.length&&!/^\s*```/.test(lines[i]))code.push(lines[i++]);if(i<lines.length)i++;
        const language=fence[1].trim(), source=code.join('\n');
        const wrap=node('div','m-chat-card m-code'), pre=node('pre','m-chat-card-body');
        const copy=button('复制','m-copy-code',()=>onCopy(source));
        copy.setAttribute('aria-label','复制代码');
        pre.append(node('code','',source));
        const heading=node('div','m-chat-card-heading');
        heading.append(node('span','',language||'代码'));
        const actions=node('div','m-chat-card-actions');
        actions.append(copy);
        wrap.append(heading,pre,actions);
        parent.append(wrap);continue;
      }
      if(i+1<lines.length&&line.includes('|')&&/^\s*\|?\s*:?-{3,}/.test(lines[i+1])) {
        const wrap=node('div','m-table-wrap'),table=node('table'),head=node('thead'),row=node('tr');
        cells(line).forEach(v=>{const th=node('th');inlineMarkdown(th,v);row.append(th);});head.append(row);table.append(head);i+=2;
        const body=node('tbody');while(i<lines.length&&lines[i].includes('|')&&lines[i].trim()) {const tr=node('tr');cells(lines[i++]).forEach(v=>{const td=node('td');inlineMarkdown(td,v);tr.append(td);});body.append(tr);}table.append(body);wrap.append(table);parent.append(wrap);continue;
      }
      const heading=line.match(/^(#{1,4})\s+(.+)$/);if(heading){const h=node('h'+Math.min(4,heading[1].length+1));inlineMarkdown(h,heading[2]);parent.append(h);i++;continue;}
      if(/^\s*([-*+] |\d+[.)] )/.test(line)) {const ordered=/^\s*\d/.test(line),list=node(ordered?'ol':'ul');while(i<lines.length&&/^\s*([-*+] |\d+[.)] )/.test(lines[i])){const li=node('li');inlineMarkdown(li,lines[i++].replace(/^\s*([-*+] |\d+[.)] )/,''));list.append(li);}parent.append(list);continue;}
      if(/^>\s?/.test(line)){const quote=node('blockquote');let content=[];while(i<lines.length&&/^>\s?/.test(lines[i]))content.push(lines[i++].replace(/^>\s?/,''));inlineMarkdown(quote,content.join('\n'));parent.append(quote);continue;}
      let paragraph=[line];i++;while(i<lines.length&&lines[i].trim()&&!/^\s*```|^#{1,4}\s|^>|^\s*([-*+] |\d+[.)] )/.test(lines[i])){if(i+1<lines.length&&lines[i].includes('|')&&/^\s*\|?\s*:?-{3,}/.test(lines[i+1]))break;paragraph.push(lines[i++]);}
      const p=node('p');inlineMarkdown(p,paragraph.join('\n'));parent.append(p);
    }
  }
  function itemText(item) {
    if(typeof item?.text==='string')return item.text;
    if(Array.isArray(item?.content))return item.content.map(part=>typeof part==='string'?part:(part.text||part.type==='image'&&'[图片]'||part.type==='localImage'&&'[图片]'||'')).filter(Boolean).join('\n');
    if(Array.isArray(item?.summary))return item.summary.map(part=>typeof part==='string'?part:part.text||'').join('\n');
    return '';
  }
  function threadTitle(thread) {return text(thread?.name||thread?.title||thread?.preview).replace(/\s+/g,' ').trim().slice(0,70)||'新对话';}
  const PERMISSION_LABELS = {':read-only':'只读',':workspace':'默认权限',':danger-full-access':'完全访问'};
  const ROUTE_LABELS = {tailscale:'Tailscale',wifi:'Wi-Fi'};
  function permissionLabel(profile) {return PERMISSION_LABELS[profile]||profile||'沿用设置';}
  function threadGroups(threads, projects) {
    const groups=new Map(projects.map(project=>[
      'project:'+project.id, {key:'project:'+project.id,name:project.name,project,threads:[]},
    ]));
    for(const thread of threads){
      const project=thread.projectId&&groups.get('project:'+thread.projectId);
      if(project){project.threads.push(thread);continue;}
      const section=thread.section;
      const key=section?.name?'section:'+section.id:'recent';
      if(!groups.has(key))groups.set(key,{key,name:section?.name||'其他对话',threads:[]});
      groups.get(key).threads.push(thread);
    }
    return Array.from(groups.values()).filter(group=>group.threads.length);
  }
  function threadTime(thread){
    const timestamp=thread.recencyAt||thread.updatedAt||thread.createdAt;
    if(!timestamp)return '';
    const date=new Date(typeof timestamp==='number'&&timestamp<1e12?timestamp*1000:timestamp);
    if(Number.isNaN(date.getTime()))return '';
    return new Intl.DateTimeFormat('zh-CN',date.toDateString()===new Date().toDateString()
      ?{hour:'2-digit',minute:'2-digit',hour12:false}:{month:'short',day:'numeric'}).format(date);
  }
  function connectionRoutes(rows){
    const routes=[];
    for(const row of Array.isArray(rows)?rows:[]){
      if(!Object.hasOwn(ROUTE_LABELS,row?.mode))continue;
      try{
        const url=new URL(row.origin);
        if(url.protocol==='https:'&&url.href===url.origin+'/')routes.push({mode:row.mode,origin:url.origin});
      }catch(_){}
    }
    return routes;
  }
  const DESKTOP_EFFORT_LABELS = {none:'无',minimal:'极低',low:'轻度',medium:'中',high:'高',xhigh:'极高',max:'Max',ultra:'Ultra',auto:'自动'};
  function effortLabel(value){return Object.hasOwn(DESKTOP_EFFORT_LABELS,value)?DESKTOP_EFFORT_LABELS[value]:value;}
  function toolSummary(item){const active=isActiveStatus(item.status)||item.streaming,failed=item.status==='failed',completed=item.status==='completed';const detail=text(item.command)||text(item.changes?.[0]?.path)||text(item.tool)||text(item.query);const labels={reasoning:active?'正在思考':'思考过程',commandExecution:failed?'命令未完成':active?'正在运行':completed?'已运行':'运行命令',fileChange:failed?'文件更新未完成':active?'正在编辑':completed?'已编辑':'更新文件',mcpToolCall:active?'正在调用工具':'调用工具',webSearch:active?'正在搜索':'搜索资料',dynamicToolCall:active?'正在使用工具':'使用工具'};return (labels[item.type]||'执行过程')+(detail?' '+detail:'');}
  function uniqueId() {if(globalThis.crypto?.randomUUID)return crypto.randomUUID();const a=new Uint8Array(16);if(globalThis.crypto?.getRandomValues)crypto.getRandomValues(a);else throw new Error('secure_random_unavailable');return Array.from(a,x=>x.toString(16).padStart(2,'0')).join('');}
  function isActiveStatus(status) {const value=typeof status==='string'?status:status?.type;return ['active','inProgress','running'].includes(value);}
  class SSEDecoder {
    constructor(){this.buffer='';}
    push(chunk){this.buffer+=chunk;this.buffer=this.buffer.replace(/\r\n/g,'\n');const output=[];let boundary;
      while((boundary=this.buffer.indexOf('\n\n'))!==-1){const frame=this.buffer.slice(0,boundary);this.buffer=this.buffer.slice(boundary+2);let id='',data=[];
        frame.split('\n').forEach(line=>{if(line.startsWith('id:'))id=line.slice(3).trim();else if(line.startsWith('data:'))data.push(line.slice(5).replace(/^ /,''));});
        if(data.length){try{output.push({id,event:JSON.parse(data.join('\n'))});}catch(_){throw new Error('invalid_event_stream');}}
      }return output;
    }
  }
  class ApiError extends Error {constructor(code,status=0){super(code);this.code=code;this.status=status;}}
  const ERRORS={
    pairing_required:'这台手机的连接已失效，请重新配对。',invalid_or_expired_ticket:'配对链接已过期或已使用，请在电脑上重新生成。',
    device_account_mismatch:'电脑已切换账号。请为当前账号重新配对。',account_changed:'电脑账号已切换，正在重新载入。',account_or_runtime_changed:'电脑连接有变化，正在核对当前状态。',
    runtime_or_account_unavailable:'电脑暂时无法连接，请确认应用已打开。',upstream_unavailable:'电脑暂时没有响应，请稍后重试。',thread_not_authorized:'当前账号无法打开这段对话，请重新选择。',
    approval_expired:'这个操作已经处理，请查看最新进度。',approval_already_attempted:'这个确认已经提交，正在等待电脑处理。',thread_dispatch_pending:'上一条消息还在核对，请稍等。',
    invalid_or_foreign_cursor:'需要重新同步这段对话。',resync_required:'正在重新同步对话。',upstream_rpc_error:'电脑未能完成这次操作，请检查电脑上的状态。',
    attachment_unavailable:'附件已失效，请重新添加。',attachment_too_large:'单个附件最大 20 MB。',attachment_storage_full:'电脑的附件空间已满。',
    command_conflict:'这条操作的状态发生变化，请重新打开对话。',native_request_required:'这一步需要在电脑上继续。',
    permission_profile_unavailable:'电脑的权限选项已变化，请重新选择。',
    route_ticket_expired:'切换链接已失效，请回到原来的网页重新切换。'
  };
  function explain(error) {return ERRORS[error?.code]||'连接暂时中断，你的草稿仍保留在这台手机上。';}

  class NativeApp {
    constructor(options={}) {
      this.preview=options.preview??(document.documentElement.dataset.preview==='true'||new URLSearchParams(location.search).get('preview')==='1');
      this.scene=new URLSearchParams(location.search).get('scene')||'chat';
      this.token='';this.device=null;this.host=null;this.scope='';this.epoch=0;this.view=0;
      this.routes=[];this.transferThread='';
      this.threads=[];this.threadCursor=null;this.thread=null;this.items=[];this.itemNodes=new Map();this.itemCursor=null;this.activeTurn=null;
      this.projects=[];this.threadSearch='';this.archived=false;this.threadRequest=0;this.closedGroups=new Set();
      this.cursors=new Map();this.seenEvents=new Map();this.itemVersions=new Map();this.snapshotItems=new Set();this.snapshotTimer=null;this.refreshRevision=0;
      this.fileDrafts=new Map();
      this.approvals=new Map();this.pending=new Map();this.models=[];this.selectedModel='';this.selectedEffort='';this.modelCursor=null;
      this.modelError=false;this.selectedPermission='';this.threadOptions=new Map();
      this.connected=false;this.hydrating=false;this.eventBuffer=[];this.stream=null;this.streamReady=false;this.cursor='';this.retryTimer=null;
      this.panel='';this.panelOpener=null;this.draftCwd='';this.draftProject='';this.creating=false;this.toastTimer=null;this.threadLoading=false;this.connectionAttempt=0;
      this.viewportFrame=0;this.viewportWidth=window.innerWidth;
      this.previewApi=this.preview?new PreviewAPI(this):null;
    }
    context(){return {hostId:this.host?.hostId,scope:this.scope,epoch:this.epoch};}
    same(context){return context.epoch===this.epoch&&context.scope===this.scope&&context.hostId===this.host?.hostId;}
    draftKey(thread=this.thread?.id){return 'cgr.native.draft.v1:'+this.host?.hostId+':'+this.scope+':'+(thread||'new');}
    selectedKey(){return 'cgr.native.selected.v1:'+this.host?.hostId+':'+this.scope;}
    pendingKey(){return 'cgr.native.pending.v1:'+this.host?.hostId+':'+this.scope+':'+this.device?.deviceId;}
    savePending(){if(this.preview||!this.scope)return;const rows=Array.from(this.pending.values()).map(p=>({commandId:p.commandId,threadId:p.threadId,text:p.text,state:p.state,operation:p.operation,turnId:p.turnId,clientMessageId:p.clientMessageId,files:p.files}));storeSet(this.pendingKey(),JSON.stringify(rows));}
    restorePending(){if(this.preview||this.pending.size)return;try{const rows=JSON.parse(storeGet(this.pendingKey())||'[]');for(const p of rows){if(typeof p.commandId==='string'&&typeof p.threadId==='string'&&typeof p.text==='string'&&['turn.start','turn.steer','thread.create'].includes(p.operation))this.pending.set(p.threadId,{...p,state:p.state==='rejected'?'rejected':'unknown',context:this.context()});}}catch(_){}}
    draftSave(){if(!this.preview&&this.scope)storeSet(this.draftKey(),$('nativeMessage').value);}
    draftRestore(){ $('nativeMessage').value=this.preview?'':storeGet(this.draftKey())||'';this.resizeComposer();}
    async api(path,options={}) {
      if(this.preview)return this.previewApi.request(path,options);
      const context=options.context||this.context(),url=new URL(path,location.origin);
      if(options.scoped!==false){url.searchParams.set('hostId',context.hostId||'');url.searchParams.set('accountScope',context.scope);}
      Object.entries(options.query||{}).forEach(([k,v])=>{if(v!==null&&v!==undefined&&v!=='')url.searchParams.set(k,String(v));});
      const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),options.file?120000:options.method==='POST'?70000:14000);
      try {
        const headers={};if(this.token)headers.Authorization='Bearer '+this.token;if(options.body)headers['Content-Type']='application/json';
        const response=await fetch(url,{method:options.method||'GET',headers,body:options.file??(options.body?JSON.stringify(options.body):undefined),signal:controller.signal,cache:'no-store',credentials:'omit'});
        let result;try{result=await response.json();}catch(_){throw new ApiError('invalid_response',response.status);}
        if(!response.ok||result.ok===false)throw new ApiError(result.code||'request_failed',response.status);
        return result;
      }catch(error){if(error instanceof ApiError)throw error;throw new ApiError('network_unavailable');}finally{clearTimeout(timer);}
    }
    async boot() {
      fillIcons();this.setTheme(storeGet(PREFS)||'system');this.bind();this.viewport();
      if(this.preview){this.token='preview-only';this.device={deviceId:'preview-device',followAccount:false};$('nativePreview').hidden=false;
        if(this.scene==='pair'){this.showPair();$('nativePairDescription').textContent='配对页预览';return;}
        await this.connect();return;
      }
      let saved;try{saved=JSON.parse(storeGet(STORAGE)||'null');}catch(_){}
      if(saved&&typeof saved.token==='string'){this.device=saved;this.token=saved.token;this.routes=connectionRoutes(saved.routes);}
      const fragment=new URLSearchParams(location.hash.slice(1)), transfer=fragment.get('nxSwitch');
      if(transfer){
        history.replaceState(history.state,'',location.pathname+location.search);
        try{
          const claimed=await this.api('/v1/routes/claim',{method:'POST',scoped:false,
            body:{ticket:transfer,origin:location.origin}});
          this.device={deviceId:claimed.deviceId,token:claimed.token,followAccount:!!claimed.followAccount};
          this.token=claimed.token;this.transferThread=fragment.get('thread')||'';
          storeSet(STORAGE,JSON.stringify(this.device));
        }catch(error){if(!this.token){this.showPair(explain(error));return;}}
      }
      const url=new URL(location.href),ticket=url.searchParams.get('pair');
      if(ticket){url.searchParams.delete('pair');history.replaceState(history.state,'',url.pathname+url.search+url.hash);await this.pair(ticket);return;}
      if(!this.token){this.showPair();return;}
      await this.connect();
    }
    bind() {
      document.addEventListener('click',event=>{const action=event.target.closest('[data-action]');if(action){event.preventDefault();this.action(action.dataset.action);}const suggestion=event.target.closest('[data-suggestion]');if(suggestion){$('nativeMessage').value=suggestion.dataset.suggestion;this.draftSave();this.resizeComposer();$('nativeMessage').focus();}});
      $('nativePairForm').addEventListener('submit',event=>{event.preventDefault();this.pair($('nativePairLink').value.trim());});
      $('nativeComposer').addEventListener('submit',event=>{event.preventDefault();this.send();});
      $('nativeMessage').addEventListener('input',()=>{this.draftSave();this.resizeComposer();});
      $('nativeComposer').addEventListener('focusin',event=>{
        if(event.target===$('nativeMessage'))$('nativeComposer').dataset.motion='true';
        this.renderComposer();
      });
      $('nativeComposer').addEventListener('focusout',()=>requestAnimationFrame(()=>this.renderComposer()));
      $('nativeMessage').addEventListener('transitionend',event=>{if(event.propertyName==='width')this.measureComposer();});
      $('nativeMessage').addEventListener('keydown',event=>{if(event.key==='Enter'&&(event.ctrlKey||event.metaKey)&&!event.isComposing){event.preventDefault();this.send();}});
      $('nativeSearch').addEventListener('input',()=>{
        clearTimeout(this.searchTimer);
        this.searchTimer=setTimeout(()=>this.filterThreads(this.archived),240);
      });
      $('nativeRecent').addEventListener('click',()=>this.filterThreads(false));
      $('nativeArchived').addEventListener('click',()=>this.filterThreads(true));
      $('nativeOlder').addEventListener('click',()=>this.older());
      this.bindDrawerSwipe();
      $('nativeThreadList').addEventListener('scroll',event=>{
        const list=event.currentTarget;
        if(this.panel==='drawer'&&!this.threadError&&list.scrollHeight-list.scrollTop-list.clientHeight<100)
          this.loadThreads().catch(()=>{});
      },{passive:true});
      $('nativeChat').addEventListener('scroll',()=>{$('nativeLatest').hidden=this.nearBottom();},{passive:true});
      window.addEventListener('resize',()=>this.viewport());window.visualViewport?.addEventListener('resize',()=>this.viewport());window.visualViewport?.addEventListener('scroll',()=>this.viewport(),{passive:true});
      window.addEventListener('popstate',()=>this.closePanel(false));
      window.addEventListener('offline',()=>{if(!this.preview)this.offline('手机网络已断开。连接恢复后，你可以继续发送。');});
      window.addEventListener('online',()=>{if(!this.preview&&this.token)this.connect();});
      document.addEventListener('visibilitychange',()=>{this.draftSave();if(!document.hidden&&!this.preview&&this.token&&!this.streamReady)this.connect();});
      document.addEventListener('keydown',event=>{if(!this.panel)return;if(event.key==='Escape'){event.preventDefault();this.closePanel();}
        if(event.key==='Tab'){const root=this.panel==='drawer'?$('nativeDrawer'):$('nativeSheet');const list=Array.from(root.querySelectorAll('button:not([disabled]),input:not([disabled]),a[href],summary')).filter(el=>!el.hidden);if(!list.length)return;const first=list[0],last=list[list.length-1];if(event.shiftKey&&document.activeElement===first){event.preventDefault();last.focus();}else if(!event.shiftKey&&document.activeElement===last){event.preventDefault();first.focus();}}});
    }
    bindDrawerSwipe(){
      const drawer=$('nativeDrawer'), overlay=$('nativeOverlay');
      const ignored='input,textarea,select,pre,table,[contenteditable],.m-composer';
      const reduced=matchMedia('(prefers-reduced-motion: reduce)');
      let gesture=null, settling=false;
      const paint=progress=>{
        drawer.style.setProperty('--m-drawer-x',String((progress-1)*100)+'%');
        overlay.style.setProperty('--m-overlay-opacity',String(progress));
      };
      const finish=(point,event)=>{
        const drag=gesture;gesture=null;
        if(!drag?.tracking)return;
        const dx=point?(point.clientX-drag.x)*(drag.closing?-1:1):0;
        const commit=!!point&&dx>=Math.min(96,drag.width*.22)
          &&Math.abs(point.clientY-drag.y)<dx*.75;
        if(commit&&event.cancelable)event.preventDefault();
        const opened=commit?!drag.closing:drag.closing;
        if(commit&&!drag.closing){
          drawer.inert=false;drawer.removeAttribute('aria-hidden');
          this.openPanel('drawer');
        }
        settling=true;
        drawer.dataset.gesture=overlay.dataset.gesture='settle';
        paint(opened?1:0);
        const clean=()=>{
          if(commit&&drag.closing&&this.panel==='drawer')this.closePanel(true,false);
          if(!this.panel){
            drawer.hidden=true;overlay.hidden=true;
          }
          drawer.removeAttribute('aria-hidden');drawer.inert=false;
          for(const element of [drawer,overlay])delete element.dataset.gesture;
          drawer.style.removeProperty('--m-drawer-x');
          overlay.style.removeProperty('--m-overlay-opacity');
          settling=false;
        };
        if(reduced.matches)clean();else setTimeout(clean,210);
      };
      document.addEventListener('touchstart',event=>{
        if(gesture||settling||event.touches.length!==1||$('nativeApp').hidden
          ||event.target.closest?.(ignored))return;
        const point=event.touches[0], closing=this.panel==='drawer';
        if((!closing&&(this.panel||event.target.closest?.('button,a,label,summary')))
          ||point.clientX<18||point.clientX>window.innerWidth-18)return;
        gesture={id:point.identifier,x:point.clientX,y:point.clientY,closing,tracking:false};
      },{passive:true});
      document.addEventListener('touchmove',event=>{
        if(!gesture)return;
        if(event.touches.length!==1||event.touches[0].identifier!==gesture.id){finish(null,event);return;}
        const point=event.touches[0], dx=(point.clientX-gesture.x)*(gesture.closing?-1:1);
        const dy=Math.abs(point.clientY-gesture.y);
        if(!gesture.tracking){
          if(dy>12&&dy>Math.abs(dx)){gesture=null;return;}
          if(dx<10||dx<dy*1.35)return;
          if((gesture.closing&&this.panel!=='drawer')||(!gesture.closing&&this.panel)){gesture=null;return;}
          gesture.tracking=true;
          delete drawer.dataset.entering;
          delete overlay.dataset.entering;
          drawer.dataset.gesture=overlay.dataset.gesture='drag';
          if(!gesture.closing){
            drawer.inert=true;drawer.setAttribute('aria-hidden','true');
            drawer.hidden=false;overlay.hidden=false;
            this.renderThreads();
          }
          gesture.width=drawer.offsetWidth;
        }
        if(event.cancelable)event.preventDefault();
        const travel=Math.max(0,Math.min(1,dx/gesture.width));
        paint(gesture.closing?1-travel:travel);
      },{passive:false});
      document.addEventListener('touchend',event=>{
        if(!gesture)return;
        const point=Array.from(event.changedTouches).find(point=>point.identifier===gesture.id);
        if(point)finish(point,event);
      },{passive:false});
      document.addEventListener('touchcancel',event=>finish(null,event),{passive:true});
    }
    viewport(){
      if(this.viewportFrame)return;
      this.viewportFrame=requestAnimationFrame(()=>{
        this.viewportFrame=0;
        const viewport=window.visualViewport, height=viewport?.height||window.innerHeight, width=window.innerWidth;
        if(width!==this.viewportWidth){this.viewportWidth=width;this.measureComposer();}
        const style=document.documentElement.style;
        style.setProperty('--viewport-height',height+'px');
        style.setProperty('--viewport-bottom',Math.max(0,window.innerHeight-height-(viewport?.offsetTop||0))+'px');
      });
    }
    setTheme(theme){this.theme=['light','dark'].includes(theme)?theme:'system';if(this.theme==='system')document.documentElement.removeAttribute('data-theme');else document.documentElement.dataset.theme=this.theme;storeSet(PREFS,this.theme);}
    async copy(value){try{await navigator.clipboard.writeText(value);this.toast('已复制');}catch(_){const area=node('textarea');area.value=value;area.style.cssText='position:fixed;left:-9999px';document.body.append(area);area.select();try{if(!document.execCommand('copy'))throw new Error();this.toast('已复制');}catch(__){this.toast('请长按文字进行复制');}area.remove();}}
    toast(message){clearTimeout(this.toastTimer);$('nativeToast').textContent=message;$('nativeToast').hidden=false;this.toastTimer=setTimeout(()=>$('nativeToast').hidden=true,3000);}
    showPair(message='') {this.disconnectStream();this.connected=false;this.closePanel(false,false);$('nativeApp').hidden=true;$('nativePair').hidden=false;$('nativePairError').hidden=!message;$('nativePairError').textContent=message;}
    async pair(raw) {
      let ticket=raw;try{if(/^https?:\/\//i.test(raw)){const url=new URL(raw);if(url.origin!==location.origin){throw new ApiError('different_host');}ticket=url.searchParams.get('pair')||'';}}catch(error){$('nativePairError').textContent=error.code==='different_host'?'请在浏览器中直接打开这条配对链接，再连接对应电脑。':'这条链接无法识别，请重新复制电脑上的配对链接。';$('nativePairError').hidden=false;return;}
      this.showPair();$('nativePairSubmit').disabled=true;$('nativePairSubmit').textContent='正在连接…';
      try{if(!ticket||ticket.length>512)throw new ApiError('invalid_or_expired_ticket');const result=await this.api('/v1/pair',{method:'POST',scoped:false,body:{ticket,name:'我的手机'}});
        this.resetContext();this.device={deviceId:result.deviceId,token:result.token,followAccount:!!result.followAccount};this.token=result.token;
        if(!this.preview)storeSet(STORAGE,JSON.stringify(this.device));$('nativePairLink').value='';await this.connect();
      }catch(error){this.showPair(explain(error));}finally{$('nativePairSubmit').disabled=false;$('nativePairSubmit').textContent='配对';}
    }
    async connect() {
      clearTimeout(this.retryTimer);if(!this.token)return this.showPair();const attempt=++this.connectionAttempt,token=this.token;
      $('nativeApp').hidden=false;$('nativePair').hidden=true;$('nativeConnectionLabel').textContent='正在连接电脑';$('nativeConnectionDot').dataset.state='connecting';
      try{const result=await this.api('/v1/hosts',{scoped:false});if(attempt!==this.connectionAttempt||token!==this.token)return;const hosts=result.hosts||[];const host=hosts.find(h=>h.hostId===this.host?.hostId)||hosts[0];if(!host)throw new ApiError('runtime_or_account_unavailable');
        const changed=!!this.scope&&(this.scope!==host.accountScope||this.host?.hostId!==host.hostId);
        if(changed){this.draftSave();this.resetContext();this.toast('已载入电脑当前账号的对话');}
        this.host=host;this.hosts=hosts;this.scope=host.accountScope||'';
        this.routes=connectionRoutes(result.routes);
        if(!this.preview)storeSet(STORAGE,JSON.stringify({...this.device,routes:this.routes}));
        this.restorePending();
        this.connected=host.status==='connected'||this.preview;this.renderConnection();
        if(!this.connected){this.offline('设备已配对，ChatGPT 会话暂不可用。');return;}
        this.banner('');await Promise.all([this.loadThreads(true),this.loadModels(),this.loadProjects()]);if(attempt!==this.connectionAttempt||token!==this.token)return;
        const saved=this.preview?(this.scene==='empty'?null:'preview-design'):this.transferThread||storeGet(this.selectedKey());
        this.transferThread='';
        let candidate=this.thread&&!changed?this.thread:this.threads.find(t=>t.id===saved);
        if(!candidate&&saved){
          const context=this.context();
          try{candidate=(await this.api('/v1/threads/'+encodeURIComponent(saved),{context})).thread;}
          catch(error){if(![403,404].includes(error.status))throw error;}
          if(attempt!==this.connectionAttempt||!this.same(context))return;
        }
        if(candidate)await this.openThread(candidate);else this.newThread(false);
        if(this.preview&&this.scene==='offline')this.offline('界面预览：电脑暂时离线，草稿会留在手机上。');
      }catch(error){if(attempt!==this.connectionAttempt||token!==this.token)return;if(['pairing_required','device_account_mismatch'].includes(error.code)){this.resetContext();this.showPair(explain(error));return;}this.offline(explain(error));}
    }
    resetContext(){
      this.epoch++;this.view++;this.disconnectStream();this.closePanel(false,false);clearTimeout(this.snapshotTimer);clearTimeout(this.retryTimer);this.snapshotTimer=null;
      this.thread=null;this.items=[];this.itemNodes.clear();this.pending.clear();this.fileDrafts.clear();this.approvals.clear();this.models=[];this.selectedModel='';this.selectedEffort='';this.threads=[];this.activeTurn=null;
      clearTimeout(this.searchTimer);this.threadRequest++;this.threadCursor=null;this.threadSearch='';this.archived=false;this.closedGroups.clear();this.projects=[];this.modelError=false;
      this.threadOptions.clear();this.selectedPermission='';this.draftProject='';
      delete $('nativeComposer').dataset.motion;
      $('nativeSearch').value='';
      this.cursors.clear();this.seenEvents.clear();this.itemVersions.clear();this.snapshotItems.clear();this.cursor='';this.eventBuffer=[];
      this.creating=false;this.hydrating=false;this.resyncing=false;this.stopPending=false;this.threadLoading=false;this.draftCwd='';this.connected=false;this.scope='';this.host=null;
      $('nativeMessages').replaceChildren();$('nativeMessage').value='';this.renderApprovals();
    }
    hostName(){return text(this.host?.displayName||this.host?.name)||(this.host?.hostId==='local'?'我的电脑':text(this.host?.hostId))||'我的电脑';}
    renderHeader(){
      const title=$('nativeTopTitle');if(!title)return;
      title.textContent=this.thread?threadTitle(this.thread):'新对话';title.title=title.textContent;
      const project=this.projects.find(row=>row.id===(this.thread?.projectId||this.draftProject));
      const location=project?.name||text(this.thread?.cwd||this.draftCwd).split(/[\\/]/).filter(Boolean).pop();
      $('nativeConnectionLabel').textContent=[location,this.hostName()].filter(Boolean).join(' · ');
      $('nativeConnectionDot').dataset.state=this.connected?'online':this.host?'offline':'connecting';
    }
    renderConnection(){$('nativeDrawerHost').textContent=this.hostName();this.renderHeader();this.renderComposer();}
    offline(message){this.connected=false;this.streamReady=false;this.renderConnection();this.banner(message,'重试连接',()=>{if(this.preview){this.connected=true;this.renderConnection();this.banner('');}else this.connect();});if(!this.preview&&this.token&&!document.hidden){clearTimeout(this.retryTimer);this.retryTimer=setTimeout(()=>this.connect(),7000);}}
    banner(message,action,handler,tone='warn'){$('nativeBanner').hidden=!message;$('nativeBannerText').textContent=message;$('nativeBanner').dataset.tone=tone;$('nativeBannerAction').hidden=!action;$('nativeBannerAction').textContent=action||'';$('nativeBannerAction').onclick=handler||null;}
    filterThreads(archived){
      clearTimeout(this.searchTimer);
      const search=$('nativeSearch').value.trim();
      if(search===this.threadSearch&&archived===this.archived)return;
      this.threadSearch=search;this.archived=archived;this.threads=[];this.threadCursor=null;
      $('nativeThreadList').scrollTop=0;
      this.loadThreads(true).catch(error=>{this.toast(explain(error));});
    }
    async loadThreads(reset=false){
      if(!reset&&(this.threadLoading||!this.threadCursor))return;
      const context=this.context(), request=++this.threadRequest;
      const cursor=reset?null:this.threadCursor;
      this.threadLoading=true;this.threadError=false;this.renderThreads();
      try{
        const query={limit:60,cursor,search:this.threadSearch,archived:this.archived};
        const result=await this.api('/v1/threads',{context,query});
        if(!this.same(context)||request!==this.threadRequest)return;
        const byId=new Map((reset?[]:this.threads).map(thread=>[thread.id,thread]));
        for(const thread of result.data||[])if(typeof thread.id==='string')byId.set(thread.id,thread);
        this.threads=Array.from(byId.values());
        this.threadCursor=result.nextCursor!==cursor?result.nextCursor||null:null;
      }catch(error){
        if(!this.same(context)||request!==this.threadRequest)return;
        this.threadError=true;throw error;
      }finally{
        if(this.same(context)&&request===this.threadRequest){
          this.threadLoading=false;this.renderThreads();
        }
      }
    }
    async loadProjects(){
      if(!this.host?.capabilities?.projects)return;
      const context=this.context(), projects=[], seen=new Set();
      let cursor=null;
      try{
        do{
          const result=await this.api('/v1/projects',{context,query:{cursor,limit:100}});
          if(!this.same(context))return;
          projects.push(...(result.data||[]));
          cursor=result.nextCursor||null;
          if(seen.has(cursor))break;
          seen.add(cursor);
        }while(cursor);
        this.projects=projects;this.renderThreads();this.renderHeader();
      }catch(_){}
    }
    async loadModels(more=false){
      const context=this.context();
      try{
        const result=await this.api('/v1/models',{context,query:{limit:50,cursor:more?this.modelCursor:null}});
        if(!this.same(context))return;
        const rows=(result.data||result.models||[]).filter(model=>!model.hidden);
        this.models=Array.from(new Map([...(more?this.models:[]),...rows].map(row=>[row.model||row.id,row])).values());
        this.modelCursor=result.nextCursor||null;this.modelError=false;this.renderComposer();
      }catch(_){if(this.same(context))this.modelError=true;}
    }
    renderThreads(){
      const list=$('nativeThreadList'), scroll=list.scrollTop;list.replaceChildren();
      $('nativeRecent').setAttribute('aria-pressed',String(!this.archived));
      $('nativeArchived').setAttribute('aria-pressed',String(this.archived));
      list.setAttribute('aria-busy',String(this.threadLoading));
      for(const group of threadGroups(this.threads,this.projects)){
        const block=node('details','m-thread-section'), head=node('summary','m-thread-group');
        block.open=!!this.threadSearch||!this.closedGroups.has(group.key);
        head.append(icon(group.project?'folder':'history'),node('span','',group.name),icon('chevronDown'));
        block.append(head);
        block.addEventListener('toggle',()=>{
          if(this.threadSearch)return;
          if(block.open)this.closedGroups.delete(group.key);else this.closedGroups.add(group.key);
        });
        for(const thread of group.threads){
          const row=button('','m-thread',()=>this.openThread(thread).catch(error=>this.handleError(error)));
          if(thread.id===this.thread?.id)row.setAttribute('aria-current','true');
          const title=threadTitle(thread), preview=text(thread.preview).replace(/\s+/g,' ').trim();
          const info=node('span','m-thread-info'), name=node('strong','m-thread-name',title);
          info.append(name);row.title=title;
          if(preview&&preview!==title)info.append(node('span','m-thread-preview',preview));
          row.append(info);
          const time=threadTime(thread);
          if(isActiveStatus(thread.status))row.append(node('span','m-thread-active','进行中'));
          else if(time)row.append(node('span','m-thread-time',time));
          block.append(row);
        }
        list.append(block);
      }
      if(this.threadLoading)list.append(node('p','m-thread-empty','正在读取对话…'));
      else if(this.threadError)list.append(button('重试读取对话','m-thread-more',()=>this.loadThreads(!this.threadCursor).catch(()=>{})));
      else if(!this.threads.length)list.append(node('p','m-thread-empty',this.threadSearch?'未找到对话':this.archived?'暂无归档对话':'暂无对话'));
      if(this.threadCursor&&!this.threadLoading&&!this.threadError)list.append(button('加载更多对话','m-thread-more',()=>this.loadThreads().catch(()=>{})));
      list.scrollTop=scroll;
    }
    saveThreadOptions(){
      this.threadOptions.set(this.thread?.id||'new',{
        model:this.selectedModel,effort:this.selectedEffort,permission:this.selectedPermission,
      });
    }
    restoreThreadOptions(thread){
      const saved=this.threadOptions.get(thread?.id||'new')||{};
      this.selectedModel=saved.model||'';this.selectedEffort=saved.effort||'';this.selectedPermission=saved.permission||'';
    }
    newThread(close=true){
      this.draftSave();this.saveThreadOptions();
      if(this.thread?.cwd){this.draftCwd=this.thread.cwd;this.draftProject=this.thread.projectId||'';}
      this.view++;this.disconnectStream();clearTimeout(this.snapshotTimer);this.snapshotTimer=null;
      this.thread=null;this.restoreThreadOptions(null);this.items=[];this.itemCursor=null;
      this.itemNodes.clear();this.itemVersions.clear();this.snapshotItems.clear();this.activeTurn=null;this.stopPending=false;
      this.hydrating=false;this.eventBuffer=[];this.approvals.clear();this.cursor='';
      $('nativeMessages').replaceChildren();$('nativeOlder').hidden=true;$('nativeLoading').hidden=true;$('nativeEmpty').hidden=false;
      this.draftRestore();if(!this.preview)storeRemove(this.selectedKey());
      this.renderApprovals();this.renderMessages();this.renderThreads();if(close)this.closePanel();
    }
    async openThread(thread,options={}) {
      if(!thread?.id)return;
      this.draftSave();this.saveThreadOptions();this.view++;const view=this.view,context=this.context();this.disconnectStream();clearTimeout(this.snapshotTimer);this.snapshotTimer=null;
      if(options.resync){this.cursors.delete(thread.id);this.seenEvents.delete(thread.id);}
      this.thread=thread;this.restoreThreadOptions(thread);this.items=[];this.itemCursor=null;this.activeTurn=null;this.stopPending=false;
      this.approvals.clear();this.itemNodes.clear();this.itemVersions.clear();this.snapshotItems.clear();this.cursor=this.cursors.get(thread.id)||'';this.readyCursor='';this.hydrating=true;this.eventBuffer=[];
      $('nativeMessages').replaceChildren();$('nativeEmpty').hidden=true;$('nativeLoading').hidden=false;$('nativeOlder').hidden=true;
      this.draftRestore();this.renderApprovals();this.renderComposer();this.renderThreads();this.closePanel();if(!this.preview)storeSet(this.selectedKey(),thread.id);
      try{
        await this.openStream(thread.id,context,view,this.cursor);
        if(view!==this.view||!this.same(context))return;
        // A fresh native thread has no materialized history before its first turn.
        // Only our immediate create ACK or the bridge's scoped proof permits this path.
        const meta=options.fresh?{thread,pendingApprovals:[]}:await this.api('/v1/threads/'+encodeURIComponent(thread.id),{context});
        if(view!==this.view||!this.same(context))return;
        const [historyPage,turns]=options.fresh||meta.firstTurnPending===true?
          [{data:[],nextCursor:null},{data:[]}]:await Promise.all([
            this.api('/v1/threads/'+encodeURIComponent(thread.id)+'/items',{context,query:{limit:60,sortDirection:'desc'}}),
            this.api('/v1/threads/'+encodeURIComponent(thread.id)+'/turns',{context,query:{limit:10,sortDirection:'desc'}})
          ]);
        if(view!==this.view||!this.same(context))return;
        this.thread={...thread,...meta.thread};this.items=(historyPage.data||[]).slice().reverse().map(e=>this.normalizeItem(e));this.itemCursor=historyPage.nextCursor||null;
        this.snapshotItems=new Set(this.items.map(item=>item.id));
        const active=(turns.data||[]).find(t=>isActiveStatus((t.turn||t).status));this.activeTurn=active?(active.turn||active).id:null;
        for(const approval of meta.pendingApprovals||[]){if(approval.requestId)this.approvals.set(approval.requestId,{...approval,state:approval.state==='dispatching'?'sending':approval.state||'waiting'});}
        this.hydrating=false;
        for(const event of this.eventBuffer.splice(0))this.applyEvent(event,context,view);
        if(!this.cursor&&this.readyCursor){this.cursor=this.readyCursor;this.cursors.set(thread.id,this.cursor);}
        this.renderApprovals();this.renderMessages(true);
        const pending=this.pending.get(thread.id);if(pending?.state==='unknown')this.reconcile(pending);
        if(this.preview&&this.scene==='approval')this.previewApi.approval();
        return true;
      }catch(error){
        if(view!==this.view||!this.same(context))return;
        this.hydrating=false;this.connected=false;this.disconnectStream();this.renderConnection();this.handleError(error);
        return false;
      }finally{if(view===this.view&&this.same(context)){$('nativeLoading').hidden=true;this.renderComposer();}}
    }
    normalizeItem(entry){const item=entry.item||entry;return {...item,id:item.id||entry.id||'unknown-item',turnId:entry.turnId||item.turnId,text:itemText(item)};}
    async refreshItems(){
      if(!this.thread)return;const view=this.view,context=this.context(),id=this.thread.id,versions=new Map(this.itemVersions),refresh=++this.refreshRevision;
      const page=await this.api('/v1/threads/'+encodeURIComponent(id)+'/items',{context,query:{limit:60,sortDirection:'desc'}});
      if(view!==this.view||!this.same(context)||refresh!==this.refreshRevision)return;
      for(const entry of (page.data||[]).slice().reverse()){
        const item=this.normalizeItem(entry),old=this.items.find(e=>e.id===item.id);
        if((this.itemVersions.get(item.id)||0)!==(versions.get(item.id)||0))continue;
        if(old?.streaming&&!this.snapshotItems.has(item.id))continue;
        this.upsertItem(item);
      }
      this.renderMessages();
    }
    scheduleSnapshot(){if(this.snapshotTimer)return;const view=this.view,context=this.context();this.snapshotTimer=setTimeout(()=>{this.snapshotTimer=null;if(view===this.view&&this.same(context))this.refreshItems().catch(()=>{});},350);}
    async older(){if(!this.itemCursor||!this.thread)return;const view=this.view,context=this.context(),scroll=$('nativeChat'),height=scroll.scrollHeight;$('nativeOlder').disabled=true;
      try{const page=await this.api('/v1/threads/'+encodeURIComponent(this.thread.id)+'/items',{context,query:{limit:60,sortDirection:'desc',cursor:this.itemCursor}});if(view!==this.view||!this.same(context))return;const existing=new Set(this.items.map(e=>e.id));this.items=(page.data||[]).slice().reverse().map(e=>this.normalizeItem(e)).filter(e=>!existing.has(e.id)).concat(this.items);this.itemCursor=page.nextCursor||null;this.renderMessages();scroll.scrollTop+=scroll.scrollHeight-height;}catch(e){this.handleError(e);}finally{$('nativeOlder').disabled=false;}}
    upsertItem(item,fromEvent=false){const index=this.items.findIndex(i=>i.id===item.id);if(index<0)this.items.push(item);else this.items[index]={...this.items[index],...item};if(fromEvent)this.itemVersions.set(item.id,(this.itemVersions.get(item.id)||0)+1);}
    nearBottom(){const el=$('nativeChat');return el.scrollHeight-el.scrollTop-el.clientHeight<90;}
    latest(){requestAnimationFrame(()=>{$('nativeChat').scrollTop=$('nativeChat').scrollHeight;$('nativeLatest').hidden=true;});}
    renderMessages(forceBottom=false){const follow=forceBottom||this.nearBottom(),container=$('nativeMessages'),used=new Set();
      const ordered = [];
      for(const item of this.items){if(!item?.id)continue;const type=item.type;const user=type==='userMessage',answer=type==='agentMessage';const content=item.text||itemText(item);if(!content&&(user||answer))continue;
        if(!user&&!answer&&!['reasoning','commandExecution','fileChange','mcpToolCall','webSearch','dynamicToolCall'].includes(type))continue;
        used.add(item.id);let record=this.itemNodes.get(item.id);if(!record){const article=node('article','m-message');article.dataset.role=user?'user':'assistant';article.dataset.itemId=item.id;record={element:article,signature:''};this.itemNodes.set(item.id,record);}
        const signature=JSON.stringify([type,content,item.status,item.command,item.changes,item.aggregatedOutput,item.streaming]);
        let restoreTool=null;
        if(record.signature!==signature){const previousTool=record.element.querySelector('details.m-tool'),previousOutput=previousTool?.querySelector('pre'),toolState=previousTool?{open:previousTool.open,top:previousOutput?.scrollTop||0,left:previousOutput?.scrollLeft||0}:null;record.signature=signature;record.element.replaceChildren();if(user||answer){const body=node('div','m-message-body');if(user)body.textContent=content;else renderMarkdown(body,content,t=>this.copy(t));record.element.append(body);if(answer&&!item.streaming){const actions=node('div','m-message-actions'),copy=button('','m-icon-button',()=>this.copy(content));copy.setAttribute('aria-label','复制回复');copy.append(icon('copy'));actions.append(copy);record.element.append(actions);}}
          else {const details=node('details','m-tool'),summary=node('summary');summary.append(icon(type==='reasoning'?'spark':'code'),node('span','',toolSummary(item)));const output=content||text(item.aggregatedOutput)||text(item.command)||(Array.isArray(item.changes)?item.changes.map(change=>text(change.path)+(text(change.diff)?'\n'+change.diff:'')).join('\n\n'):'')||text(item.tool)||'操作详情由电脑提供',outputNode=node('pre','',output);details.open=!!toolState?.open;details.append(summary,outputNode);record.element.append(details);if(toolState)restoreTool={element:outputNode,...toolState};}
        }
        ordered.push({element:record.element,restoreTool});
      }
      for(const [id,record] of this.itemNodes){if(!used.has(id)){record.element.remove();this.itemNodes.delete(id);}}
      // Keep unchanged articles attached so streaming preserves selection and focus.
      let next = container.firstElementChild;
      for (const {element,restoreTool} of ordered) {
        if (element === next) next = next.nextElementSibling;
        else container.insertBefore(element,next);
        if (restoreTool) {
          restoreTool.element.scrollTop = restoreTool.top;
          restoreTool.element.scrollLeft = restoreTool.left;
        }
      }
      container.querySelectorAll('[data-pending]').forEach(el=>el.remove());const pending=this.pending.get(this.thread?.id||'new');if(pending){const article=node('article','m-message');article.dataset.role='user';article.dataset.pending='true';article.append(node('div','m-message-body',[pending.text,...(pending.files||[]).map(file=>file.name)].filter(Boolean).join('\n')));const delivery=node('div','m-delivery',pending.state==='unknown'?'正在确认是否已送达':pending.state==='rejected'?'未能发送':pending.state==='acknowledged'?'已发送，正在同步对话':'正在发送…');if(pending.state==='unknown')delivery.append(button('核对状态','',()=>this.reconcile(pending)));if(pending.state==='rejected')delivery.append(button('放回输入框','',()=>{const input=$('nativeMessage');if(input.value.trim()!==pending.text)input.value=pending.text+(input.value?'\n\n'+input.value:'');this.restoreFiles(pending.threadId,pending.files);this.pending.delete(pending.threadId);this.savePending();this.draftSave();this.resizeComposer();this.renderMessages();}));article.append(delivery);container.append(article);}
      $('nativeOlder').hidden=!this.itemCursor;$('nativeWorking').hidden=!this.activeTurn;$('nativeEmpty').hidden=!!this.thread||!!pending;this.renderComposer();if(follow)this.latest();
    }
    currentModel(){const current=this.selectedModel||this.thread?.model;return this.models.find(m=>(m.model||m.id)===current)||(!current?this.models.find(m=>m.isDefault):null);}
    effortOptions(model=this.currentModel()){return (Array.isArray(model?.supportedReasoningEfforts)?model.supportedReasoningEfforts:[]).filter(option=>typeof option.reasoningEffort==='string'&&option.reasoningEffort);}
    fileKey(thread=this.thread?.id){return this.draftKey(thread)+':files:'+this.device?.deviceId;}
    files(thread=this.thread?.id){
      if(!this.host?.capabilities?.attachments)return [];
      const key=this.fileKey(thread);
      if(!this.fileDrafts.has(key)){
        let saved=[];
        try{saved=JSON.parse(storeGet(key)||'[]');}catch(_){}
        this.fileDrafts.set(key,Array.isArray(saved)?saved.filter(file=>file?.id&&file.name):[]);
      }
      return this.fileDrafts.get(key);
    }
    setFiles(thread,files){
      const key=this.fileKey(thread);
      this.fileDrafts.set(key,files);
      if(!this.preview&&this.scope)storeSet(key,JSON.stringify(files.filter(file=>file.id)));
    }
    attachSheet(){
      if(!this.host?.capabilities?.attachments||!this.connected)return;
      const root=this.sheet('添加附件');
      for(const [label,glyph] of [['拍照','camera'],['照片','image'],['文件','paperclip']]){
        const row=node('label','m-sheet-row m-attachment-option');
        const picker=node('input','');
        picker.type='file';
        picker.setAttribute('aria-label',label);
        if(glyph!=='paperclip')picker.accept='image/*';
        if(glyph==='camera')picker.setAttribute('capture','environment');
        else picker.multiple=true;
        picker.addEventListener('change',()=>{
          this.addFiles(Array.from(picker.files||[]));
          this.closePanel();
        });
        row.append(icon(glyph),node('span','',label),picker);
        root.append(row);
      }
    }
    addFiles(chosen){
      if(!this.connected||!this.host?.capabilities?.attachments)return;
      const thread=this.thread?.id||'new', files=this.files(thread);
      if(chosen.length+files.length>8)this.toast('每条消息最多添加 8 个附件。');
      for(const file of chosen.slice(0,Math.max(0,8-files.length))){
        if(!file.size||file.size>20*1024*1024){this.toast('单个附件最大 20 MB。');continue;}
        const pending={key:uniqueId(),name:file.name,file,state:'uploading'};
        this.setFiles(thread,[...this.files(thread),pending]);
        this.uploadFile(pending,thread);
      }
      this.resizeComposer();
    }
    async uploadFile(pending,thread){
      const context=this.context();
      pending.state='uploading';
      this.renderComposer();
      try{
        const {attachment}=await this.api('/v1/uploads',{method:'POST',file:pending.file,query:{name:pending.name},context});
        if(!this.same(context))return;
        this.setFiles(thread,this.files(thread).map(file=>file===pending?attachment:file));
      }catch(error){
        if(!this.same(context))return;
        pending.state='failed';
        this.toast(ERRORS[error.code]||'附件未上传，点重试。');
      }
      this.resizeComposer();
    }
    renderFiles(files,thread){
      const root=$('nativeAttachments');
      root.hidden=!files.length;
      // The composer repaints when streams arrive. Keep focused attachment buttons in place.
      const signature=JSON.stringify(files.map(file=>[file.id||file.key,file.state]));
      if(root.dataset.signature===signature)return;
      root.dataset.signature=signature;
      root.replaceChildren();
      for(const file of files){
        const chip=node('div','m-attachment');
        const name=node('span','m-attachment-name',file.name);
        name.title=file.name;
        chip.append(icon(file.image?'image':'paperclip'),name);
        if(file.state==='failed')chip.append(button('重试','',()=>this.uploadFile(file,thread)));
        const remove=button('','',()=>{this.setFiles(thread,this.files(thread).filter(item=>item!==file));this.resizeComposer();});
        remove.setAttribute('aria-label','移除 '+file.name);
        remove.append(icon('close'));
        chip.append(remove);
        root.append(chip);
      }
    }
    restoreFiles(thread,files=[]){
      if(!files.length)return;
      const current=this.files(thread);
      this.setFiles(thread,[...files.filter(file=>!current.some(other=>other.id===file.id)),...current]);
    }
    renderComposer(){
      const input=$('nativeMessage'), send=$('nativeSend'), stop=$('nativeStop');
      const thread=this.thread?.id||'new', pending=this.pending.get(thread), value=input.value.trim(), files=this.files(thread);
      const hasInput=!!value||files.length>0, attachments=!!this.host?.capabilities?.attachments;
      send.disabled=!this.connected||!hasInput||files.length>8||files.some(file=>!file.id)||!!pending||this.creating||this.hydrating||!!this.thread&&!this.streamReady;
      send.hidden=!!this.activeTurn&&!hasInput;
      $('nativeAddAttachment').hidden=!attachments;
      $('nativeAddAttachment').disabled=!this.connected;
      $('nativeComposer').dataset.media=String(attachments);
      this.renderFiles(files,thread);
      stop.hidden=!this.activeTurn;
      stop.disabled=!this.connected||this.stopPending;
      input.placeholder=this.activeTurn?'补充说明…':'输入消息…';
      const current=this.selectedModel||this.thread?.model, model=this.currentModel();
      const effort=this.selectedEffort||(!this.selectedModel?this.thread?.reasoningEffort:'');
      $('nativeModelLabel').textContent=(model?.displayName||model?.name||current||'默认模型')+(effort?' · '+effortLabel(effort):'');
      const modelButton=$('nativeModelButton');
      const permissionButton=$('nativePermissionButton'), hasPermissions=!!this.host?.capabilities?.permissionProfiles;
      modelButton.disabled=!this.connected;
      permissionButton.hidden=!hasPermissions;
      permissionButton.disabled=!this.connected;
      $('nativePermissionLabel').textContent=permissionLabel(this.selectedPermission);
      const focus=document.activeElement;
      const composer=$('nativeComposer');
      composer.dataset.permissions=String(hasPermissions);
      composer.dataset.expanded=String(hasInput||focus===input);
      this.renderHeader();
    }
    resizeComposer(){
      this.renderComposer();
      this.measureComposer();
    }
    measureComposer(){
      const input=$('nativeMessage');
      input.style.height='0px';
      const height=Math.max(44,Math.min(input.scrollHeight,180));
      input.style.removeProperty('height');
      $('nativeComposer').style.setProperty('--m-input-height',height+'px');
    }
    disconnectStream(){if(this.stream)this.stream.abort();this.stream=null;this.streamReady=false;if(this.previewApi)this.previewApi.listener=null;}
    openStream(threadId,context,view,after='') {
      this.disconnectStream();const controller=new AbortController();this.stream=controller;
      if(this.preview){this.previewApi.listener=event=>this.onEvent(event,context,view);this.streamReady=true;return Promise.resolve();}
      let resolveReady,rejectReady,settled=false,handshook=false;
      const ready=new Promise((resolve,reject)=>{resolveReady=resolve;rejectReady=reject;});
      const failReady=error=>{if(!settled){settled=true;rejectReady(error);}};
      const timer=setTimeout(()=>{failReady(new ApiError('stream_ready_timeout'));controller.abort();},this.streamReadyTimeout||6000);
      controller.signal.addEventListener('abort',()=>{clearTimeout(timer);failReady(new ApiError('stream_cancelled'));},{once:true});
      const run=async()=>{
        try{
          const url=new URL('/v1/events',location.origin);url.searchParams.set('hostId',context.hostId);url.searchParams.set('accountScope',context.scope);url.searchParams.set('threadIds',threadId);
          const headers={Authorization:'Bearer '+this.token};if(after)headers['Last-Event-ID']=after;
          const response=await fetch(url,{headers,signal:controller.signal,cache:'no-store',credentials:'omit'});
          if(!response.ok){let result={};try{result=await response.json();}catch(_){}throw new ApiError(result.code||'stream_unavailable',response.status);}
          if(!response.body)throw new ApiError('stream_unavailable');
          const reader=response.body.getReader(),decode=new TextDecoder(),parser=new SSEDecoder();
          while(true){const {value,done}=await reader.read();if(done)break;
            for(const record of parser.push(decode.decode(value,{stream:true}))){
              if(!this.same(context)||view!==this.view)return;
              if(record.event.type==='ready'){
                handshook=true;this.streamReady=true;this.connected=true;if(!after)this.readyCursor=record.event.data?.cursor||'';
                clearTimeout(timer);if(!settled){settled=true;resolveReady();}continue;
              }
              if(!handshook)throw new ApiError('invalid_event_stream');
              this.onEvent({...record.event,cursor:record.event.cursor||record.id},context,view);
            }
          }
          if(!controller.signal.aborted&&this.same(context)&&view===this.view)throw new ApiError('stream_closed');
        }catch(error){
          failReady(error);if(controller.signal.aborted||!this.same(context)||view!==this.view)return;
          this.streamReady=false;
          if(['resync_required','invalid_or_foreign_cursor'].includes(error.code)){this.cursor='';this.resync();return;}
          if(!handshook)return; // openThread owns failures before the ready acknowledgement.
          if(['account_changed','device_account_mismatch','pairing_required'].includes(error.code)){this.handleError(error);return;}
          this.connected=false;this.renderConnection();this.banner('连接中断，正在重新连接电脑。','重试连接',()=>this.connect());
          clearTimeout(this.retryTimer);this.retryTimer=setTimeout(()=>this.connect(),2500);
        }finally{clearTimeout(timer);failReady(new ApiError('stream_closed'));}
      };run();return ready;
    }
    onEvent(event,context,view){if(!this.same(context)||view!==this.view||event.accountScope&&event.accountScope!==context.scope||event.threadId&&event.threadId!==this.thread?.id)return;
      if(event.type==='device_revoked'){this.resetContext();this.showPair(explain({code:'pairing_required'}));return;}
      if(['account_changed','account_unavailable'].includes(event.type)){this.draftSave();this.resetContext();this.renderConnection();this.banner('电脑账号已变化，正在重新载入。');this.connect();return;}
      if(event.type==='runtime_disconnected'){this.disconnectStream();this.offline('电脑连接暂时中断，正在恢复。');return;}
      if(event.type==='resync_required'){this.cursor='';this.resync();return;}
      if(this.hydrating){this.eventBuffer.push(event);return;}this.applyEvent(event,context,view);
    }
    applyEvent(event,context,view){if(!this.same(context)||view!==this.view)return;const p=event.data||{},type=event.type,thread=this.thread?.id;
      if(Number.isFinite(event.seq)&&event.seq<=(this.seenEvents.get(thread)||0))return;
      let followApproval = false;
      if(type==='item/started'||type==='item/completed'){
        const item=this.normalizeItem({item:p.item||{},turnId:p.turnId}),old=this.items.find(i=>i.id===item.id);
        if(item.id!=='unknown-item'){
          if(type==='item/completed'){item.streaming=false;this.snapshotItems.delete(item.id);this.upsertItem(item,true);}
          else if(this.snapshotItems.has(item.id)){this.scheduleSnapshot();}
          else {item.streaming=true;if(old?.text)item.text=old.text;this.upsertItem(item,true);}
        }
        if(p.item?.type==='userMessage'){const pending=this.pending.get(thread);if(pending?.clientMessageId&&pending.clientMessageId===p.item.clientId&&pending.state==='acknowledged'){this.pending.delete(thread);this.savePending();}}
      }
      else if(type==='item/agentMessage/delta'){
        if(this.snapshotItems.has(p.itemId)){this.scheduleSnapshot();}
        else {let item=this.items.find(i=>i.id===p.itemId);if(!item){item={id:p.itemId,type:'agentMessage',turnId:p.turnId,text:'',streaming:true};this.items.push(item);}item.text+=text(p.delta);item.streaming=true;this.itemVersions.set(p.itemId,(this.itemVersions.get(p.itemId)||0)+1);}
      }
      else if(type==='turn/started'){this.activeTurn=p.turn?.id||p.turnId||this.activeTurn;}
      else if(type==='turn/completed'){if(!this.activeTurn||this.activeTurn===(p.turn?.id||p.turnId))this.activeTurn=null;this.stopPending=false;this.items.forEach(i=>{if(i.turnId===(p.turn?.id||p.turnId))i.streaming=false;});this.refreshItems().catch(()=>{});}
      else if (type === 'approval_requested') {
        const previous = this.approvals.get(p.requestId);
        followApproval = !previous && this.nearBottom();
        this.approvals.set(p.requestId,{...p,state:previous?.state||'waiting'});
        this.renderApprovals();
      }
      else if(type==='approval_resolved'){const approval=this.approvals.get(p.requestId);if(approval){approval.state='resolved';this.renderApprovals();}}
      else if(type==='command_receipt'){const pending=this.pending.get(p.threadId||this.thread?.id);if(pending?.commandId===p.commandId)this.applyReceipt(pending,p);}
      else if(type==='native_request_required'){this.banner('有一步操作需要在电脑上继续。');}
      else if(type==='thread/name/updated'&&p.name){this.thread.name=p.name;}
      if(Number.isFinite(event.seq))this.seenEvents.set(thread,event.seq);if(event.cursor){this.cursor=event.cursor;this.cursors.set(thread,event.cursor);}
      this.renderMessages(followApproval);
    }
    async resync(){if(this.resyncing||!this.thread)return;this.resyncing=true;const context=this.context();this.banner('正在同步最新对话…');const thread=this.thread;try{await this.openThread(thread,{resync:true});if(this.same(context)&&this.connected)this.banner('');}finally{if(this.same(context))this.resyncing=false;}}
    async command(operation,payload,threadId,context=this.context(),commandId=uniqueId()) {return this.api('/v1/commands',{method:'POST',scoped:false,body:{commandId,hostId:context.hostId,accountScope:context.scope,...(threadId?{threadId}:{}),operation,payload}});}
    async send() {
      const value=$('nativeMessage').value.trim(), fileSource=this.thread?.id||'new', files=this.files(fileSource);
      if((!value&&!files.length)||files.length>8||files.some(file=>!file.id)||!this.connected||this.creating||this.hydrating||this.thread&&!this.streamReady||this.pending.has(fileSource))return;
      const context=this.context(),originView=this.view,originalThread=this.thread,originalTurn=this.activeTurn;
      const chosenModel=this.selectedModel,chosenPermission=this.selectedPermission;
      const chosenEffort=this.effortOptions().some(option=>option.reasoningEffort===this.selectedEffort)?this.selectedEffort:'';
      let thread=this.thread;
      if(!thread){this.creating=true;const creationId=uniqueId(),creation={commandId:creationId,threadId:'new',text:value,files,state:'dispatching',operation:'thread.create',context};if(files.length)this.setFiles('new',[]);this.pending.set('new',creation);this.savePending();$('nativeMessage').value='';this.draftSave();this.resizeComposer();this.renderMessages();try{
          const payload={};
          if(this.draftCwd)payload.cwd=this.draftCwd;
          if(this.draftProject)payload.projectId=this.draftProject;
          if(chosenModel)payload.model=chosenModel;
          if(chosenPermission)payload.permissions=chosenPermission;
          const result=await this.command('thread.create',payload,null,context,creationId);
          if(!this.same(context))return;if(result.state!=='acknowledged'||!result.result?.thread?.id){creation.state=['rejected','failed'].includes(result.state)?'rejected':'unknown';this.savePending();this.banner(creation.state==='rejected'?'新对话未能创建，消息内容已保留。':'暂时无法确认新对话是否创建成功，消息内容已保留。',creation.state==='unknown'?'核对状态':null,()=>this.reconcile(creation));this.renderMessages();return;}
          this.pending.delete('new');this.savePending();thread={...result.result.thread,model:result.result.model||result.result.thread.model||chosenModel};
          this.threadOptions.set(thread.id,{model:chosenModel,effort:chosenEffort,permission:chosenPermission});
          if(!this.archived){this.threads=this.threads.filter(t=>t.id!==thread.id);this.threads.unshift(thread);}
          if(this.view===originView&&!this.thread){const nextDraft=$('nativeMessage').value,attached=await this.openThread(thread,{fresh:true});if(!this.same(context))return;if(this.thread?.id===thread.id){$('nativeMessage').value=attached?nextDraft:value+(nextDraft?'\n\n'+nextDraft:'');this.draftSave();this.resizeComposer();}
            if(!attached){this.restoreFiles(thread.id,files);this.resizeComposer();return;}
          }else this.renderThreads();
        }catch(error){if(this.same(context)){creation.state=error.status&&error.status<500?'rejected':'unknown';this.savePending();this.handleError(error);this.renderMessages();}return;}finally{if(this.same(context)){this.creating=false;this.renderComposer();}}}
      const operation=originalThread&&originalTurn?'turn.steer':'turn.start',commandId=uniqueId();const pending={commandId,threadId:thread.id,text:value,files,state:'dispatching',context,operation};
      if(originalThread&&files.length)this.setFiles(fileSource,this.files(fileSource).filter(file=>!files.includes(file)));
      this.pending.set(thread.id,pending);this.savePending();
      const payload={input:value?[{type:'text',text:value}]:[]};
      if(files.length)payload.attachmentIds=files.map(file=>file.id);
      if(operation==='turn.steer')payload.expectedTurnId=originalTurn;
      else {
        if(chosenModel)payload.model=chosenModel;
        if(chosenEffort)payload.effort=chosenEffort;
        if(chosenPermission&&originalThread)payload.permissions=chosenPermission;
      }
      if(this.thread?.id===thread.id){if(originalThread&&$('nativeMessage').value.trim()===value)$('nativeMessage').value='';this.draftSave();this.resizeComposer();this.renderMessages(true);}
      try{const receipt=await this.command(operation,payload,thread.id,context,commandId);if(!this.same(context))return;this.applyReceipt(pending,receipt);}
      catch(error){if(!this.same(context))return;pending.state=error.status&&error.status<500?'rejected':'unknown';if(pending.state==='unknown')this.banner('正在确认消息是否已送达，请勿重复发送。','核对状态',()=>this.reconcile(pending));else this.handleError(error);}
      this.savePending();if(this.thread?.id===thread.id)this.renderMessages(true);if(pending.state==='unknown')this.reconcile(pending);
    }
    applyReceipt(pending,receipt){if(!this.same(pending.context)||this.pending.get(pending.threadId)!==pending)return;if(pending.state==='acknowledged'&&receipt.state!=='acknowledged')return;pending.state=receipt.state==='failed'?'rejected':receipt.state;pending.turnId=receipt.result?.turn?.id||receipt.result?.turnId||pending.turnId;pending.clientMessageId=receipt.result?.clientUserMessageId||pending.clientMessageId;
      if(receipt.state==='acknowledged'&&pending.operation==='thread.create'){
        const thread=receipt.result?.thread;if(!thread?.id){pending.state='unknown';this.savePending();return;}
        this.pending.delete('new');this.threads=this.threads.filter(t=>t.id!==thread.id);this.threads.unshift(thread);if(!this.preview)storeSet(this.draftKey(thread.id),pending.text);
        this.restoreFiles(thread.id,pending.files);
        if(!this.thread)this.openThread(thread).then(()=>{if(this.same(pending.context)&&this.thread?.id===thread.id){$('nativeMessage').value=pending.text;this.draftSave();this.resizeComposer();this.banner('对话已创建，这条消息还未发送。');}});else this.toast('对话已创建，原消息已放回该对话的输入框。');this.renderThreads();
      }
      else if(receipt.state==='acknowledged'){if(this.thread?.id===pending.threadId){this.banner('');this.refreshItems().then(()=>{if(this.same(pending.context)&&this.thread?.id===pending.threadId&&this.pending.get(pending.threadId)===pending&&pending.clientMessageId&&this.items.some(item=>item.type==='userMessage'&&item.clientId===pending.clientMessageId)){this.pending.delete(pending.threadId);this.savePending();this.renderMessages();}}).catch(()=>{});}else this.pending.delete(pending.threadId);}
      else if(pending.state==='rejected'){this.toast('这条消息没有发送成功，内容已保留。');}
      else if(receipt.state==='unknown'&&this.thread?.id===pending.threadId)this.banner('消息可能已送达，正在核对电脑上的记录。','核对状态',()=>this.reconcile(pending));
      this.savePending();this.renderComposer();
    }
    async reconcile(pending){if(pending.checking||!this.same(pending.context))return;pending.checking=true;
      try{const receipt=await this.api('/v1/commands/'+encodeURIComponent(pending.commandId),{context:pending.context});if(!this.same(pending.context))return;this.applyReceipt(pending,receipt);if(receipt.state==='unknown')this.toast('尚未确认是否送达，内容会继续保留，不会重复发送。');}
      catch(error){if(this.same(pending.context))this.handleError(error);}finally{pending.checking=false;if(this.same(pending.context)&&(this.thread?.id||'new')===pending.threadId)this.renderMessages();}}
    async stop(){if(!this.thread||!this.activeTurn||this.stopPending||!this.connected||!this.streamReady)return;const context=this.context(),view=this.view,id=this.thread.id,turn=this.activeTurn;this.stopPending=true;this.renderComposer();try{const result=await this.command('turn.interrupt',{turnId:turn},id,context);if(this.same(context)){if(result.state==='acknowledged')this.toast('正在停止任务');else this.toast('停止状态尚未确认，请查看电脑上的任务。');}}catch(e){if(this.same(context))this.handleError(e);}finally{if(this.same(context)&&view===this.view){this.stopPending=false;this.renderComposer();}}}
    renderApprovals(){
      const root=$('nativeApprovals');
      root.replaceChildren();
      for(const approval of this.approvals.values()){
        if(approval.state==='resolved'){
          const done=node('div','m-approval-result');
          done.append(icon('check'),node('span','','审批已处理'));
          root.append(done);
          continue;
        }
        const card=node('section','m-chat-card m-approval'), content=node('div','m-chat-card-body');
        const head=node('div','m-chat-card-heading');
        const title=approval.state==='response_written'?'等待电脑确认':approval.state==='unknown'?'请在电脑核对审批':'需要确认';
        head.append(icon('shield'),node('span','',title));
        card.append(head);
        const request=approval.request||{};
        if(request.reason)content.append(node('p','',request.reason));
        const detail=text(request.command)||text(request.commandText)||text(request.cwd)||text(request.grantRoot);
        if(detail)content.append(node('pre','',detail));
        if(request.reason||detail)card.append(content);
        if(approval.state==='waiting'||approval.state==='sending'){
          const row=node('div','m-chat-card-actions'), decisions=approval.decisions||[];
          for(const decision of ['decline','accept','cancel']){
            if(!decisions.includes(decision))continue;
            const label={decline:'拒绝',accept:'允许这次',cancel:'取消任务'}[decision];
            const choice=button(label,decision==='accept'?'m-primary':'m-secondary',()=>this.respond(approval,decision));
            choice.disabled=!this.connected||approval.state==='sending';
            row.append(choice);
          }
          card.append(row);
        }
        root.append(card);
      }
    }
    async respond(approval,decision){if(approval.state!=='waiting'||!this.thread)return;const context=this.context(),id=this.thread.id;approval.state='sending';this.renderApprovals();try{const result=await this.command('approval.respond',{requestId:approval.requestId,decision},id,context);if(!this.same(context)||approval.state==='resolved')return;approval.state=result.state==='response_written'?'response_written':result.state==='rejected'?'resolved':'unknown';}catch(error){if(!this.same(context)||approval.state==='resolved')return;approval.state=error.code==='approval_expired'?'resolved':'unknown';this.handleError(error);}this.renderApprovals();}
    handleError(error){if(['pairing_required','device_account_mismatch'].includes(error.code)){this.resetContext();this.showPair(explain(error));return;}if(['account_changed','account_or_runtime_changed'].includes(error.code)){this.draftSave();this.resetContext();this.connect();return;}this.banner(explain(error),'重新连接',()=>this.connect(),'error');}
    openPanel(name){
      clearTimeout(this.closeTimer);
      const overlay=$('nativeOverlay'),drawer=$('nativeDrawer'),sheet=$('nativeSheet');
      for(const element of [overlay,drawer,sheet])delete element.dataset.closing;
      if(!this.panel){
        this.panelOpener=document.activeElement;
        history.pushState({...history.state,cgrNativePanel:true},'');
        if(!overlay.dataset.gesture)overlay.dataset.entering='true';
      }
      if(name==='drawer'&&this.panel!==name&&!drawer.dataset.gesture)drawer.dataset.entering='true';
      this.panel=name;overlay.hidden=false;drawer.hidden=name!=='drawer';sheet.hidden=name==='drawer';
      $('nativeApp').inert=true;$('nativePair').inert=true;
      $('nativeMenu').setAttribute('aria-expanded',String(name==='drawer'));
      if(name==='drawer'){this.renderThreads();drawer.querySelector('[data-action="close"]').focus();}
      else sheet.querySelector('button').focus();
    }
    closePanel(pop=true,animate=true){const previous=this.panel;if(!previous&&animate)return;clearTimeout(this.closeTimer);this.panel='';$('nativeMenu').setAttribute('aria-expanded','false');const finish=()=>{for(const id of ['nativeOverlay','nativeDrawer','nativeSheet']){$(id).hidden=true;delete $(id).dataset.closing;delete $(id).dataset.entering;}$('nativeApp').inert=false;$('nativePair').inert=false;if(previous&&this.panelOpener?.isConnected)this.panelOpener.focus({preventScroll:true});};
      if(previous&&animate&&!globalThis.matchMedia?.('(prefers-reduced-motion: reduce)').matches){$('nativeOverlay').dataset.closing='true';$(previous==='drawer'?'nativeDrawer':'nativeSheet').dataset.closing='true';this.closeTimer=setTimeout(()=>{if(!this.panel)finish();},180);}else finish();if(pop&&previous&&history.state?.cgrNativePanel)history.back();}
    sheet(title){$('nativeSheetTitle').textContent=title;$('nativeSheetBody').replaceChildren();this.openPanel('sheet');return $('nativeSheetBody');}
    action(name){switch(name){case'drawer':this.openPanel('drawer');break;case'close':this.closePanel();break;case'new':this.newThread();break;case'latest':this.latest();break;case'models':this.modelsSheet();break;case'permissions':this.permissionsSheet();break;case'attachments':this.attachSheet();break;case'connection':this.connectionSheet();break;case'settings':this.settingsSheet();break;case'stop':this.stop();break;case'theme':this.setTheme(this.theme==='dark'?'light':'dark');break;}}
    modelsSheet(){
      const root=this.sheet('模型'), model=this.currentModel(), group=node('div','m-config-group m-model-effort');
      const options=this.effortOptions(model);
      if(options.length>1){
        const section=node('section','m-effort'), heading=node('div','m-effort-heading');
        const selected=this.selectedEffort||(!this.selectedModel?this.thread?.reasoningEffort:'')||model.defaultReasoningEffort;
        const index=Math.max(0,options.findIndex(option=>option.reasoningEffort===selected));
        const label=node('strong');
        heading.append(node('span','','思考强度'),label);
        const slider=node('div','m-effort-slider'), rail=node('div','m-effort-rail');
        const fill=node('div','m-effort-fill'), stops=node('div','m-effort-stops');
        const dots=options.map((_,position)=>{
          const dot=node('i','m-effort-dot');
          dot.style.left=(100*position/(options.length-1))+'%';
          return dot;
        });
        stops.append(...dots);
        rail.setAttribute('aria-hidden','true');
        rail.append(fill,stops);
        const range=node('input','m-effort-range');
        range.type='range';range.min='0';range.max=String(options.length-1);range.step='1';range.value=String(index);
        range.setAttribute('aria-label','思考强度');
        const paint=(step)=>{
          label.textContent=effortLabel(options[step].reasoningEffort);
          range.setAttribute('aria-valuetext',label.textContent);
          rail.style.setProperty('--m-effort-progress',(100*step/(options.length-1))+'%');
          rail.dataset.full=String(step===options.length-1);
          dots.forEach((dot,position)=>dot.dataset.passed=String(position<=step));
        };
        paint(index);
        range.addEventListener('input',()=>{
          const step=Number(range.value);
          this.selectedEffort=options[step].reasoningEffort;
          paint(step);
          this.renderComposer();
        });
        slider.append(rail,range);
        section.append(heading,slider);
        group.append(section);
      }
      if(group.childElementCount)root.append(group);
      const choices=node('div','m-choice-list');
      const choose=(id,label)=>{
        const row=button('','m-sheet-row m-choice-row',()=>{
          if(this.selectedModel===id)return;
          this.selectedModel=id;this.selectedEffort='';this.renderComposer();this.modelsSheet();
        });
        const selected=this.selectedModel===id;
        row.setAttribute('aria-pressed',String(selected));
        row.append(node('span','',label));
        if(selected)row.append(icon('check'));
        choices.append(row);
      };
      choose('',this.thread?'沿用对话模型':'沿用电脑默认模型');
      for(const model of this.models){
        const id=model.model||model.id;
        if(id)choose(id,model.displayName||model.name||id);
      }
      root.append(choices);
      if(this.modelCursor||this.modelError)root.append(button(this.modelError?'重新读取模型':'加载更多模型','m-thread-more',async()=>{
        await this.loadModels(!this.modelError);
        if(this.panel==='sheet'&&$('nativeSheetTitle').textContent==='模型')this.modelsSheet();
      }));
    }
    async permissionsSheet(){
      const root=this.sheet('权限'), context=this.context(), view=this.view;
      const choices=node('div','m-choice-list'), status=node('p','m-sheet-description','正在读取权限…');
      root.append(choices,status);
      const choose=(id,label)=>{
        const row=button('','m-sheet-row m-choice-row',()=>{
          this.selectedPermission=id;this.saveThreadOptions();this.renderComposer();this.closePanel();
        });
        const selected=this.selectedPermission===id;
        row.setAttribute('aria-pressed',String(selected));row.append(node('span','',label));
        if(selected)row.append(icon('check'));
        choices.append(row);
      };
      choose('',this.thread?'沿用对话设置':'沿用电脑设置');
      const seen=new Set();
      let cursor=null;
      try{
        do{
          const result=await this.api('/v1/permissions',{context,query:{threadId:this.thread?.id,cursor}});
          if(!this.same(context)||view!==this.view||!status.isConnected)return;
          for(const profile of result.data||[]){
            if(profile.allowed&&typeof profile.id==='string'&&!seen.has(profile.id)){
              seen.add(profile.id);choose(profile.id,permissionLabel(profile.id));
            }
          }
          if(!result.nextCursor||result.nextCursor===cursor)break;
          cursor=result.nextCursor;
        }while(cursor);
        status.remove();
      }catch(_){
        if(!status.isConnected)return;
        status.textContent='暂时无法读取电脑的权限选项';
        root.append(button('重试','m-thread-more',()=>this.permissionsSheet()));
      }
    }
    connectionSheet(){
      const root=this.sheet('电脑连接');
      for(const host of this.hosts||[]){
        const selected=host.hostId===this.host?.hostId;
        const row=button('','m-sheet-row m-host-row',async()=>{if(!selected){this.resetContext();this.host=host;await this.connect();}this.closePanel();});
        row.disabled=host.status!=='connected'&&!this.preview;
        const info=node('span','',host.displayName||host.name||(selected?this.hostName():host.hostId));
        info.append(node('small','',this.preview?'示例设备':host.status==='connected'?(selected?'已连接':'可连接'):'离线'));
        row.append(icon('monitor'),info);
        if(selected)row.append(icon('check'));
        root.append(row);
      }
      if(this.routes.length&&this.host?.capabilities?.routeTransfer){
        root.append(node('p','m-sheet-group','连接方式'));
        const options=node('div','m-choice-list');
        for(const route of this.routes){
          const selected=route.origin===location.origin;
          const row=button('','m-sheet-row m-choice-row',()=>this.switchRoute(route,row));
          row.setAttribute('aria-pressed',String(selected));row.disabled=selected;
          row.append(node('span','',ROUTE_LABELS[route.mode]));
          if(selected)row.append(icon('check'));
          options.append(row);
        }
        root.append(options);
      }
      root.append(button('重新连接','m-secondary m-reconnect',()=>{this.closePanel();this.connect();}));
    }
    async switchRoute(route,row){
      if(route.origin===location.origin)return;
      const context=this.context(), next=new URL(route.origin);
      row.disabled=true;
      try{
        this.draftSave();
        if(this.connected){
          const result=await this.api('/v1/routes/ticket',{context,method:'POST',body:{origin:route.origin}});
          if(!this.same(context))return;
          const handoff=new URLSearchParams({nxSwitch:result.ticket});
          if(this.thread?.id)handoff.set('thread',this.thread.id);
          next.hash=handoff.toString();
        }
        location.assign(next);
      }catch(error){if(this.same(context))this.toast(explain(error));}
      finally{row.disabled=false;}
    }
    settingsSheet(){
      const root=this.sheet('设置'), themes=node('div','m-theme-options');
      root.append(node('p','m-sheet-group','外观'));
      for(const [value,label] of [['system','跟随系统'],['light','浅色'],['dark','深色']]){
        const option=button(label,'',()=>{
          this.setTheme(value);
          for(const sibling of themes.children)sibling.setAttribute('aria-pressed',String(sibling===option));
        });
        option.setAttribute('aria-pressed',String(this.theme===value));themes.append(option);
      }
      root.append(themes);
      const connection=button('','m-sheet-row m-settings-row',()=>this.connectionSheet());
      connection.append(icon('monitor'),node('span','','电脑连接'),node('small','',this.hostName()),icon('chevronDown'));
      root.append(connection);
      const field=node('label','m-field','新对话目录'), input=node('input');
      input.placeholder='电脑默认目录';input.value=this.draftCwd;input.autocomplete='off';
      input.addEventListener('change',()=>{this.draftCwd=input.value.trim();this.draftProject='';this.renderHeader();});
      field.append(input);root.append(field);
      root.append(button('解除浏览器配对','m-sheet-row m-settings-row',()=>{
        const box=this.sheet('解除配对？'), row=node('div','m-button-row');
        box.append(node('p','m-sheet-description','再次连接时需要新的配对链接。'));
        row.append(button('取消','m-secondary',()=>this.settingsSheet()),button('解除配对','m-primary',()=>{
          this.draftSave();storeRemove(STORAGE);this.token='';this.device=null;this.resetContext();this.showPair();
        }));
        box.append(row);
      }));
    }
  }

  /* Explicit preview only: every response is local and the preview banner remains visible. */
  class PreviewAPI {
    constructor(app){this.app=app;this.listener=null;this.sequence=0;this.cancelledTurns=new Set();this.threads=[{id:'preview-design',name:'让手机上的对话更顺手',updatedAt:Date.now()/1000,cwd:'/示例项目',model:'preview-model'},{id:'preview-project',name:'整理本周的项目进展',updatedAt:Date.now()/1000-86400},{id:'preview-ideas',name:'一个新的想法',updatedAt:Date.now()/1000-172800}];this.messages=new Map();this.messages.set('preview-design',[{turnId:'preview-turn',item:{id:'preview-u1',type:'userMessage',content:[{type:'text',text:'我希望在手机上自然地继续电脑上的对话。界面应该怎么设计？'}]}},{turnId:'preview-turn',item:{id:'preview-a1',type:'agentMessage',text:'可以从三个最常用的动作开始，让它们随手可达。\n\n### 对话放在最前面\n\n左上角打开历史对话，找到想继续的内容。手机和电脑可以各自停留在不同的会话。\n\n- **清楚的消息**：保留段落、列表和代码的阅读节奏。\n- **顺手的输入**：输入框贴近底部，模型选项就在旁边。\n- **及时的确认**：需要你决定时，把具体操作放在对话里。\n\n```javascript\nconst conversation = "随时接着聊";\n```\n\n你可以试试切换对话、打开模型菜单，或者在下面输入一条消息。'}}]);this.receipts=new Map();
      this.messages.set('preview-project',[
        {turnId:'preview-project-turn',item:{id:'preview-project-user',type:'userMessage',content:[{type:'text',text:'用一个界面示例，展示检查项目并整理本周进展的过程。'}]}},
        {turnId:'preview-project-turn',item:{id:'preview-project-command',type:'commandExecution',status:'completed',command:'git status --short',aggregatedOutput:'界面示例：以下为合成输出，没有实际执行命令。\n M docs/weekly-progress.md',exitCode:0}},
        {turnId:'preview-project-turn',item:{id:'preview-project-file',type:'fileChange',status:'completed',changes:[{path:'docs/weekly-progress.md',kind:{type:'update'},diff:'--- a/docs/weekly-progress.md\n+++ b/docs/weekly-progress.md\n@@ -1 +1,3 @@\n-# 项目进展\n+# 本周进展（界面示例）\n+\n+这是一段用于展示文件变更样式的合成内容，没有修改真实文件。'}]}},
        {turnId:'preview-project-turn',item:{id:'preview-project-answer',type:'agentMessage',text:'上面展示了检查项目和更新文档的界面样式。点开灰色记录，可以查看示例命令输出和文件差异。\n\n**这段历史完全是合成的 UI 示例。** 没有运行命令，也没有修改真实文件。'}}
      ]);
    }
    emit(type,data,threadId=this.app.thread?.id){const event={type,data,threadId,accountScope:'preview-scope',seq:++this.sequence,cursor:'preview-scope:'+this.sequence};this.listener?.(event);}
    async request(path,options={}){await sleep(70);const body=options.body||{},id=decodeURIComponent(path.split('/')[3]||'');
      if(path==='/v1/pair')return {deviceId:'preview-device',token:'preview-only',followAccount:false};
      if(path==='/v1/uploads')return {attachment:{id:uniqueId(),name:options.file.name,size:options.file.size,image:options.file.type.startsWith('image/')}};
      if(path==='/v1/hosts')return {hosts:[{hostId:'preview-computer',displayName:'示例电脑',accountScope:'preview-scope',status:'connected',attachmentMode:'existing-runtime',capabilities:{historyPagination:true,independentThreads:true,attachments:true,projects:true,permissionProfiles:true}}]};
      if(path==='/v1/models')return {data:[{id:'preview-model',model:'preview-model',displayName:'示例模型',
        description:'用于界面预览，不会调用真实模型',isDefault:true,defaultReasoningEffort:'medium',
        supportedReasoningEfforts:['low','medium','high','xhigh','max','ultra'].map(reasoningEffort=>({reasoningEffort})),
      }],nextCursor:null};
      if(path==='/v1/projects')return {data:[{id:'preview-app',name:'Remote 网页',roots:[{path:'/示例项目'}]},{id:'preview-work',name:'工作记录',roots:[]}],nextCursor:null};
      if(path==='/v1/permissions')return {data:[{id:':read-only',allowed:true},{id:':workspace',allowed:true},{id:':danger-full-access',allowed:false}],nextCursor:null};
      if(path==='/v1/threads'){
        if(options.query?.archived)return {data:[],nextCursor:null};
        const search=options.query?.search?.toLocaleLowerCase()||'';
        const rows=this.threads.filter(t=>threadTitle(t).toLocaleLowerCase().includes(search));
        return {data:rows.map(thread=>({...thread,projectId:thread.id==='preview-design'?'preview-app':thread.id==='preview-project'?'preview-work':thread.projectId})),nextCursor:null};
      }
      if(path.endsWith('/items'))return {data:(this.messages.get(id)||[]).slice().reverse(),nextCursor:null};
      if(path.endsWith('/turns'))return {data:[],nextCursor:null};
      if(path.startsWith('/v1/threads/'))return {thread:this.threads.find(t=>t.id===id)||{id,name:'新对话'},historyPaged:true};
      if(path.startsWith('/v1/commands/'))return this.receipts.get(id)||{state:'unknown'};
      if(path==='/v1/commands'){
        let result={};if(body.operation==='thread.create'){const thread={id:'preview-'+uniqueId(),name:'新对话',model:body.payload.model||'preview-model',updatedAt:Date.now()/1000};this.threads.unshift(thread);this.messages.set(thread.id,[]);result={thread};}
        else if(body.operation==='turn.start'||body.operation==='turn.steer'){const turn='preview-turn-'+uniqueId(),clientUserMessageId='preview-message-'+body.commandId,user={id:'preview-user-'+uniqueId(),clientId:clientUserMessageId,type:'userMessage',content:[...body.payload.input,...(body.payload.attachmentIds||[]).map(()=>({type:'text',text:'[附件]'}))]};const answer={id:'preview-answer-'+uniqueId(),type:'agentMessage',text:''};const items=this.messages.get(body.threadId)||[];items.push({turnId:turn,item:user},{turnId:turn,item:answer});this.messages.set(body.threadId,items);result={...(body.operation==='turn.steer'?{turnId:turn}:{turn:{id:turn}}),clientUserMessageId};
          setTimeout(()=>{if(this.cancelledTurns.has(turn))return;this.emit('turn/started',{turn:{id:turn}},body.threadId);this.emit('item/started',{turnId:turn,item:user},body.threadId);this.emit('item/started',{turnId:turn,item:answer},body.threadId);const parts=['这是一次界面预览。','你刚才输入的内容只在本页面中处理，','没有发送到真实电脑或模型。\n\n','真实连接后，回复会通过同一套消息流逐步显示。'];parts.forEach((part,index)=>setTimeout(()=>{if(this.cancelledTurns.has(turn))return;answer.text+=part;this.emit('item/agentMessage/delta',{turnId:turn,itemId:answer.id,delta:part},body.threadId);if(index===parts.length-1){this.emit('item/completed',{turnId:turn,item:{...answer}},body.threadId);this.emit('turn/completed',{turn:{id:turn,status:'completed'}},body.threadId);}},350+index*260));},180);
        }else if(body.operation==='turn.interrupt'){this.cancelledTurns.add(body.payload.turnId);setTimeout(()=>this.emit('turn/completed',{turn:{id:body.payload.turnId,status:'interrupted'}},body.threadId),80);}
        else if(body.operation==='approval.respond'){setTimeout(()=>this.emit('approval_resolved',{requestId:body.payload.requestId},body.threadId),250);return {state:'response_written',commandId:body.commandId,threadId:body.threadId,result:{upstreamAcknowledged:false}};}
        const receipt={state:'acknowledged',commandId:body.commandId,threadId:body.threadId,result};this.receipts.set(body.commandId,receipt);return receipt;
      }throw new ApiError('preview_route_unavailable');
    }
    approval(){this.emit('approval_requested',{requestId:'preview-approval',method:'item/commandExecution/requestApproval',request:{command:'npm test',turnId:'preview-turn'},decisions:['accept','decline']});}
  }
  const exported={NativeApp,SSEDecoder,ApiError,renderMarkdown,inlineMarkdown,safeLink,itemText,threadTitle,threadGroups,effortLabel,isActiveStatus,PreviewAPI};
  if(typeof module!=='undefined'&&module.exports)module.exports=exported;
  if(typeof window!=='undefined'){window.NativeRemote=exported;const start=()=>{if(!$('nativeApp'))return;const app=new NativeApp();window.nativeRemoteApp=app;app.boot().catch(()=>app.showPair('暂时无法连接，请重新打开电脑上的配对链接。'));};if(typeof document!=='undefined'){if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',start,{once:true});else start();}}
})();
