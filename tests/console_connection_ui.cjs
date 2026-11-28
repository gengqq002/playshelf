const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync('web/index.html', 'utf8');
class Element {
  constructor(tag='div') { this.tagName=tag.toLowerCase(); this.children=[]; this.attrs={}; this.dataset={}; this.listeners={}; this.className=''; this._text=''; this.value=''; this.disabled=false; this.hidden=false; this.open=false; this.parentNode=null;
    this.classList={add:(...xs)=>{this.className=[...new Set([...this.className.split(' ').filter(Boolean),...xs])].join(' ')},remove:(...xs)=>{this.className=this.className.split(' ').filter(x=>!xs.includes(x)).join(' ')},contains:x=>this.className.split(' ').includes(x),toggle:(x,v)=>{const on=v===undefined?!this.classList.contains(x):v;on?this.classList.add(x):this.classList.remove(x);return on;}};
  }
  get childNodes(){return this.children;} get childElementCount(){return this.children.filter(x=>x.tagName!=='#text').length;}
  get textContent(){return this._text+this.children.map(x=>x.textContent).join('');} set textContent(v){this._text=String(v); this.children=[];}
  append(...nodes){for(let n of nodes){if(typeof n!=='object'){const t=new Element('#text');t.textContent=n;n=t;}this.children.push(n);n.parentNode=this;}}
  replaceChildren(...nodes){this._text='';this.children=[];this.append(...nodes);}
  setAttribute(k,v){this.attrs[k]=String(v);if(k==='class')this.className=String(v);if(k.startsWith('data-'))this.dataset[k.slice(5).replace(/-([a-z])/g,(_,c)=>c.toUpperCase())]=String(v);}
  getAttribute(k){return this.attrs[k];} hasAttribute(k){return Object.hasOwn(this.attrs,k);} removeAttribute(k){delete this.attrs[k];}
  addEventListener(k,fn){(this.listeners[k]??=[]).push(fn);} async fire(k){for(const fn of this.listeners[k]||[])await fn({target:this,preventDefault(){}});}
  matches(q){if(q==='dialog[open]')return this.tagName==='dialog'&&this.open;if(q.startsWith('.'))return this.classList.contains(q.slice(1));if(q.startsWith('[')){const key=q.slice(1,-1);return key==='data-focus-key'?this.dataset.focusKey!==undefined:this.hasAttribute(key);}return this.tagName===q;}
  querySelectorAll(q){const result=[];for(const child of this.children){if(child.matches(q))result.push(child);result.push(...child.querySelectorAll(q));}return result;}
  querySelector(q){return this.querySelectorAll(q)[0]||null;} remove(){if(this.parentNode)this.parentNode.children=this.parentNode.children.filter(n=>n!==this);}
  showModal(){this.open=true;} close(){this.open=false;for(const fn of this.listeners.close||[])fn({});} focus(){document.activeElement=this;}
}
const ids=new Map();for(const m of html.matchAll(/<([a-z][a-z0-9]*)\b[^>]*\bid="([^"]+)"/g)){const node=new Element(m[1]);ids.set(m[2],node);}
const document={activeElement:null,title:'',getElementById:id=>{assert(ids.has(id),`Missing ${id}`);return ids.get(id);},createElement:tag=>new Element(tag),createElementNS:(_,tag)=>new Element(tag),createDocumentFragment:()=>new Element('fragment'),createTextNode:text=>{const e=new Element('#text');e.textContent=text;return e;},querySelectorAll:q=>{const nodes=[];for(const n of ids.values()){if(n.matches(q))nodes.push(n);nodes.push(...n.querySelectorAll(q));}return [...new Set(nodes)];}};


// This test uses a synthetic DOM and mocked APIs only; no LAN or console access.
let source=fs.readFileSync('web/app.js','utf8');
source=source.replace('  boot();',`  globalThis.testApp={state,bindEvents,loadConsole,setStorageTab,renderJobs,openConsoleConnection,resetConsoleConnection,renderConsoleConnection,consoleConnectionAction,connectionIsReady,lockApp,showPage,previewRetentionUpdate,executeConfirmation,setApi(fn){api=fn;}};`);
const timers=[];
const context={crypto:require('node:crypto').webcrypto,document,window:{addEventListener(){}},location:{origin:'http://test.invalid',hash:'#console',pathname:'/',search:''},history:{replaceState(){}},sessionStorage:{setItem(){throw Error('Unexpected persistence');},getItem(){return null;},removeItem(){}},URL,URLSearchParams,AbortController,setTimeout:(fn,ms)=>{const t={fn,ms};timers.push(t);return t;},clearTimeout(){},console};
context.globalThis=context;vm.runInNewContext(source,context);
const app=context.testApp;const node=id=>ids.get(id);
const flush=async()=>{for(let i=0;i<10;i++)await Promise.resolve();};
const ip='192.168.1.101';
const snapshot=(changes={})=>({address:ip,saved_address:'192.168.1.100',saved:false,engine:{online:true,version:'12.6.30'},tcp:{helper:true,loader:false},helper:{responding:true,console_name:'My PS5'},pairing:{state:'none'},readiness:{ready:false,detail:'Not ready'},...changes});
const ready=()=>snapshot({pairing:{state:'accepted'},readiness:{ready:true,detail:''}});
function session(){app.state.authenticated=true;app.state.token='synthetic-key';app.state.sessionSeq++;app.state.page='console';app.state.settings={ps5_addr:'192.168.1.100',retain_hours:24};}
function open(){app.openConsoleConnection();node('console-connection-address').value=ip;}
const event={preventDefault(){}};
(async()=>{
 session();app.bindEvents();let calls=[];
 app.setApi(async(path,options)=>{calls.push([path,options]);return snapshot();});
 app.openConsoleConnection();assert.equal(calls.length,0);assert.equal(node('console-connection-address').value,'192.168.1.100');
 assert.equal(node('console-connection-dialog').open,true);assert.equal(node('console-connection-save').disabled,true);
 node('console-connection-address').value=ip;await app.consoleConnectionAction('check');
 assert.equal(calls.length,1);assert.equal(calls[0][0],'/api/console/connection/check');assert.equal(calls[0][1].body.address,ip);
 assert.equal(calls[0][1].lockOnUnauthorized,false);assert.equal(app.state.settings.ps5_addr,'192.168.1.100');
 assert.equal(node('console-connection-pair').hidden,false);assert.equal(node('console-connection-save').disabled,true);
 assert.match(node('console-connection-steps').textContent,/端口 9120 可达/);assert.match(node('console-connection-result').textContent,/可以发起/);
 assert.equal(timers.length,0,'No automatic pairing, retry or status polling');

 app.setApi(async()=>snapshot({engine:{online:false},helper:{responding:null},tcp:{helper:null,loader:null}}));await app.consoleConnectionAction('check');
 assert.match(node('console-connection-result').textContent,/引擎未连接/);assert.equal(node('console-connection-pair').hidden,true);
 app.setApi(async()=>snapshot({helper:{responding:false}}));await app.consoleConnectionAction('check');
 assert.match(node('console-connection-result').textContent,/端口可达.*未确认/);assert.equal(node('console-connection-pair').hidden,true);
 app.setApi(async()=>snapshot({tcp:{helper:false,loader:true},helper:{responding:false}}));await app.consoleConnectionAction('check');
 assert.match(node('console-connection-guidance').textContent,/加载 Helper/);assert.match(node('console-connection-steps').textContent,/9021 可达/);
 for(const state of ['closed','blocked','wrong_console']){
  app.setApi(async()=>snapshot({pairing:{state}}));await app.consoleConnectionAction('check');
  assert.equal(node('console-connection-save').disabled,true);assert.equal(node('console-connection-pair').hidden,state==='wrong_console');
  assert.match(node('console-connection-guidance').textContent,state==='wrong_console'?/不会删除或覆盖/:/现有身份/);
 }
 app.setApi(async()=>snapshot({pairing:{state:'accepted'}}));await app.consoleConnectionAction('check');
 assert.match(node('console-connection-result').textContent,/配对已完成.*尚未就绪/);assert.equal(node('console-connection-save').disabled,true);
 app.setApi(async()=>snapshot({pairing:{state:'accepted'},readiness:{ready:'true'}}));await app.consoleConnectionAction('check');assert.equal(node('console-connection-save').disabled,true);

 // Pairing and code confirmation are explicit; leading zeros remain intact.
 app.setApi(async(path,options)=>{calls.push([path,options]);return snapshot({pairing:{state:'code'}});});
 await app.consoleConnectionAction('pair');assert.equal(node('console-connection-code-form').hidden,false);assert.equal(node('console-connection-confirm').disabled,true);
 node('console-connection-code').value='012345';await node('console-connection-code').fire('input');assert.equal(node('console-connection-confirm').disabled,false);
 const beforeInvalid=calls.length;await app.consoleConnectionAction('confirm','１２３４５６');await app.consoleConnectionAction('confirm','12345');assert.equal(calls.length,beforeInvalid);
 app.setApi(async(path,options)=>{calls.push([path,options]);assert.equal(options.body.code,'012345');return snapshot({pairing:{state:'wrong_code'}});});
 await app.consoleConnectionAction('confirm',node('console-connection-code').value);
 assert.equal(node('console-connection-code').value,'');assert.equal(node('console-connection-save').disabled,true);assert.match(node('console-connection-result').textContent,/查看主机屏幕上的新码/);
 app.setApi(async(path,options)=>{assert.equal(path,'/api/console/connection/cancel');assert.deepEqual(Object.keys(options.body),['address']);return snapshot();});
 await app.consoleConnectionAction('cancel');assert.equal(node('console-connection-code-form').hidden,true);

 // Any changed address, failed request or mismatching reply invalidates readiness.
 app.setApi(async()=>ready());await app.consoleConnectionAction('check');assert.equal(node('console-connection-save').disabled,false);
 app.setApi(async()=>{throw Error('Connection unavailable');});await app.consoleConnectionAction('check');assert.equal(node('console-connection-save').disabled,true);
 let forbidden=0;app.setApi(async()=>{forbidden++;});await app.consoleConnectionAction('save');assert.equal(forbidden,0);
 app.setApi(async()=>({...ready(),address:'192.168.1.102'}));await app.consoleConnectionAction('check');assert.match(node('console-connection-error').textContent,/不匹配/);assert.equal(node('console-connection-save').disabled,true);
 app.setApi(async()=>ready());await app.consoleConnectionAction('check');
 node('console-connection-address').value='192.168.1.102';await node('console-connection-address').fire('input');assert.equal(node('console-connection-save').disabled,true);assert.equal(app.state.consoleConnection,null);
 node('console-connection-address').value='http://192.168.1.101';await app.consoleConnectionAction('check');assert.match(node('console-connection-error').textContent,/不要填写网页/);
 node('console-connection-address').value=ip;

 // Only an explicit server-confirmed save changes the selected console.
 app.setApi(async()=>ready());await app.consoleConnectionAction('check');
 app.setApi(async(path,options)=>{assert.equal(path,'/api/console/connection/save');assert.deepEqual(Object.keys(options.body),['address']);return {...ready(),saved:true,saved_address:ip};});
 await app.consoleConnectionAction('save');assert.equal(app.state.settings.ps5_addr,ip);assert.equal(app.state.settings.retain_hours,24);assert.equal(node('ps5-address').value,ip);
 assert.equal(app.state.consoleConnectionSaved,true);assert.match(node('console-connection-result').textContent,/已保存/);assert.equal(node('console-connection-save').disabled,true);
 open();app.setApi(async()=>ready());await app.consoleConnectionAction('check');app.setApi(async()=>ready());await app.consoleConnectionAction('save');assert.equal(app.state.consoleConnectionSaved,false);assert.match(node('console-connection-error').textContent,/未保存/);

 // Duplicate clicks coalesce; close/reopen, page and login changes suppress old replies.
 open();let resolve;app.setApi(()=>new Promise(r=>resolve=r));const pending=app.consoleConnectionAction('check');await flush();
 assert.equal(node('console-connection-address').disabled,true);await app.consoleConnectionAction('check');
 node('console-connection-dialog').close();open();resolve(ready());await pending;assert.equal(app.state.consoleConnection,null);assert.equal(node('console-connection-save').disabled,true);
 let reject;app.setApi(()=>new Promise((r,j)=>{reject=j;}));const stale=app.consoleConnectionAction('check');await flush();app.lockApp();session();open();
 const denied=new Error('old key denied');denied.httpStatus=401;reject(denied);await stale;assert.equal(app.state.authenticated,true);assert.equal(app.state.consoleConnectionError,'');
 app.setApi(()=>new Promise(r=>resolve=r));const navigating=app.consoleConnectionAction('check');await flush();app.showPage('library');resolve(ready());await navigating;assert.equal(node('console-connection-dialog').open,false);assert.equal(app.state.consoleConnection,null);
 app.state.page='console';open();app.setApi(async()=>{throw denied;});await app.consoleConnectionAction('check');assert.equal(app.state.authenticated,false);
 session();open();app.setApi(async()=>snapshot({helper:{responding:true,console_name:'<img src=x onerror=alert(1)>'}}));await app.consoleConnectionAction('check');assert.match(node('console-connection-steps').textContent,/<img src=x/);assert.equal(node('console-connection-steps').querySelectorAll('img').length,0);

 // Retention changes require a server preview and separate explicit confirmation.
 node('console-connection-dialog').close();app.state.page='settings';let applied=0;calls=[];
 app.setApi(async(path,options)=>{calls.push([path,options]);if(path==='/api/cache/retention/preview')return {confirmation_token:'preview-token',retain_hours:0,auto_cleanup:true,entries:[{job_id:'old-job',title:'Old game',old_retain_hours:24,old_cleanup_at:'2026-11-29T00:00:00Z',new_cleanup_at:'2026-11-28T00:00:00Z'}],notice:'Synthetic preview'};if(path==='/api/cache/retention/apply'){applied++;assert.equal(options.body.confirmation_token,'preview-token');return {applied_count:1};}if(path==='/api/jobs')return {items:[]};throw Error(path);});
 await app.previewRetentionUpdate();assert.equal(applied,0);assert.equal(node('confirm-dialog').open,true);assert.match(node('confirm-preview').textContent,/Old game/);assert.match(node('confirm-preview').textContent,/24 小时/);assert.match(node('confirm-preview').textContent,/新清理时间/);assert.equal(node('confirm-ack').checked,false);
 await app.executeConfirmation(event);assert.equal(applied,0);node('confirm-ack').checked=true;await app.executeConfirmation(event);assert.equal(applied,1);assert.equal(node('confirm-dialog').open,false);
 assert.match(html,/先保存上方设置/);assert.match(html,/TCP 9120/);assert.match(html,/TCP 9021/);assert.match(html,/TCP 19113/);assert.match(html,/Helper 仍按现有 PS5Upload 方式载入/);

 // Cleanup states reflect server work, including a retry after a prior failure.
 app.state.jobFilter='all';
 const cleanupJob={id:'cleanup-job',title:'Installed game',phase:'completed',mode:'download_install'};
 app.state.jobs=[{...cleanupJob,cleanup_state:'checking',cleanup_error:'previous failure'}];app.renderJobs();
 assert.match(node('job-list').textContent,/正在核验并清理 NAS 缓存，较大文件需要一些时间/);assert.doesNotMatch(node('job-list').textContent,/previous failure/);
 app.state.jobs=[{...cleanupJob,cleanup_state:'pending',cleanup_at:'2999-01-01T00:00:00Z'}];app.renderJobs();assert.match(node('job-list').textContent,/预计清理 NAS 安装包/);
 app.state.jobs=[{...cleanupJob,cleanup_state:'pending',cleanup_at:'2000-01-01T00:00:00Z'}];app.renderJobs();assert.match(node('job-list').textContent,/等待清理 NAS 安装包/);
 app.state.jobs=[{...cleanupJob,cleanup_state:'cleaned',cleaned_at:'2026-11-28T00:00:00Z'}];app.renderJobs();assert.match(node('job-list').textContent,/NAS 安装包已清理/);
 app.state.jobs=[{...cleanupJob,cleanup_state:'pending',cleanup_error:'read failed'}];app.renderJobs();assert.match(node('job-list').textContent,/文件清理未完成：read failed/);

 // The PS5 file browser loads volumes independently of directory listings.
 session();app.state.page='storage';
 const volumes=node('storage-ps5-volumes');
 const folder={path:'/data',roots:['/data'],entries:[]};
 const internal={path:'/data',storage:'internal',free_bytes:0,total_bytes:4*1024**3};
 const m2={path:'/mnt/ext1',storage:'m2',free_bytes:1024**4,total_bytes:2*1024**4};
 let delayedVolumes;
 app.setApi(async path=>path==='/api/console/status' ? new Promise(resolve=>{delayedVolumes=resolve;}) : folder);
 app.setStorageTab('ps5');await flush();
 assert.equal(volumes.hidden,false);assert.match(volumes.textContent,/正在读取/);
 assert.match(node('storage-summary').textContent,/已读取项目/);
 delayedVolumes({volumes:[internal,m2]});await flush();
 assert.match(volumes.textContent,/主机内部存储.*0 B.*总容量 4.0 GB/);
 assert.match(volumes.textContent,/M\.2.*1.0 TB.*总容量 2.0 TB/);
 assert.equal(volumes.querySelectorAll('progress')[1].value,50);
 app.setApi(async path=>path==='/api/console/status' ? {volumes:[internal,{...m2,is_placeholder:true}]} : folder);
 await node('storage-refresh-button').fire('click');await flush();
 assert.match(volumes.textContent,/未报告 M\.2/);assert.equal(volumes.querySelectorAll('article').length,1);
 app.setApi(async path=>{if(path==='/api/console/status')throw Error('console offline');return folder;});
 await node('storage-refresh-button').fire('click');await flush();
 assert.match(volumes.textContent,/无法读取 PS5 存储容量/);assert.match(node('storage-summary').textContent,/已读取项目/);
 app.setApi(async path=>path==='/api/console/status' ? new Promise(resolve=>{delayedVolumes=resolve;}) : folder);
 app.setStorageTab('ps5');app.setStorageTab('nas');delayedVolumes({volumes:[m2]});await flush();
 assert.equal(volumes.hidden,true);assert.doesNotMatch(volumes.textContent,/1.0 TB/);

 // Deleting one cache row must not include other checked entries.
 session();app.state.page='storage';app.state.storageTab='nas';
 let cacheItems=[
   {name:'one.pkg',path:'one.pkg',can_delete:true,size:12},
   {name:'two.pkg',path:'two.pkg',can_delete:true,size:14},
   {name:'active',path:'active',is_dir:true,can_delete:false,blocked_reason:'正在下载'},
 ];
 let previewed=[],deleted=0;
 app.setApi(async(path,options)=>{
   if(path.startsWith('/api/cache?'))return {path:'',entries:cacheItems};
   if(path==='/api/cache/preview'){
     previewed=Array.from(options.body.paths);
     return {confirmation_token:'example-token',entries:cacheItems.filter(e=>previewed.includes(e.path))};
   }
   if(path==='/api/cache/clean'){
     assert.equal(options.body.confirmation_token,'example-token');deleted++;
     cacheItems=cacheItems.filter(e=>!previewed.includes(e.path));return {ok:true,removed_bytes:12};
   }
   if(path==='/api/status')return {};
   throw Error(path);
 });
 await node('storage-refresh-button').fire('click');await flush();
 let rows=node('storage-file-list').querySelectorAll('.storage-file-row');
 assert.equal(rows.length,3);assert.equal(rows[2].querySelector('.storage-row-delete'),null);
 const other=rows[1].querySelector('input');other.checked=true;await other.fire('change');
 rows=node('storage-file-list').querySelectorAll('.storage-file-row');
 await rows[0].querySelector('.storage-row-delete').fire('click');
 assert.deepEqual(previewed,['one.pkg']);assert.equal(deleted,0);assert.equal(node('confirm-dialog').open,true);
 await app.executeConfirmation(event);assert.equal(deleted,0);
 node('confirm-ack').checked=true;await app.executeConfirmation(event);
 assert.equal(deleted,1);assert.doesNotMatch(node('storage-file-list').textContent,/one\.pkg/);
 assert.match(node('storage-file-list').textContent,/two\.pkg/);
 app.setApi(async()=>({path:'',entries:[],cleaned_directories:2}));
 await node('storage-refresh-button').fire('click');await flush();
 assert.match(node('storage-file-list').textContent,/已清理 2 个任务的缓存/);

 // A fresh deployment with no address can enter the wizard while probes fail.
 session();app.state.settings.ps5_addr='';app.state.status={console:{address:''}};app.state.consoleLoaded=false;
 app.setApi(async(path)=>{assert(['/api/console/status','/api/console/apps'].includes(path));throw Error('Please configure the console address');});
 const emptyAddressLoad=app.loadConsole();assert.equal(node('console-connect-button').disabled,false);
 await node('console-connect-button').fire('click');assert.equal(node('console-connection-dialog').open,true);assert.equal(node('console-connection-address').value,'');
 await emptyAddressLoad;assert.equal(node('console-connection-dialog').open,true);assert.equal(app.state.authenticated,true);assert.equal(node('console-connect-button').disabled,false);assert.equal(node('console-page-error').hidden,false);
 console.log('PASS console connection UI: explicit check/pair/code/save, actual readiness, stale response isolation, retention preview and confirmation');
})().catch(error=>{console.error(error);process.exitCode=1;});
