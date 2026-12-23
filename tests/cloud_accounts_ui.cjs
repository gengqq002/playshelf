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

// Synthetic DOM and API data only; no account, credential, NAS, or PS5 access.
const navigation=[];
for(const match of html.matchAll(/<button class="nav-item[^>]*data-page="([^"]+)"[^>]*>/g)){
 const node=new Element('button');node.className='nav-item';node.setAttribute('data-page',match[1]);navigation.push(node);
}
const queryAll=document.querySelectorAll;
document.querySelectorAll=q=>[...queryAll(q),...navigation.filter(node=>node.matches(q))];
let source=fs.readFileSync('web/app.js','utf8');
const configFixture={providers:[{id:'baidu',name:'百度网盘',default_channel:'bdpan',channels:[{id:'bdpan',name:'百度 CLI',supported:true},{id:'fnos',name:'飞牛',supported:true},{id:'windows',name:'Windows',supported:false,note:'待接入'}]},{id:'quark',name:'夸克',default_channel:null,channels:[{id:'quarkcli',name:'官方 CLI',supported:false}]},{id:'115',name:'115',default_channel:null,channels:[{id:'115api',name:'官方 API',supported:false}]}],fnos:{address:'http://nas.invalid:5666',remote_root:'/vol1/downloads',mapping_id:'a'.repeat(32),expected_uk:'123456'},busy:false};
source=source.replace('  boot();',`  let fnosApi=async()=>({id:'fnos',configured:false,auth_state:'not_checked',nas_member:null,download_backend:'bdpan',verified_mapping:false}),configApi=async()=>(${JSON.stringify(configFixture)}),authApi=async()=>{throw Error('Unexpected real authorization');}; globalThis.testApp={state,bindEvents,renderCloudAccounts,loadCloudAccounts,resetCloudAccounts,lockApp,showPage,pollJobs,loadJobs,renderStatus,loadSettings,saveSettings,renderDownloadBackend,renderJobs,acceptCloudConfig,renderCloudConfiguration,saveCloudChannel,saveFnosConfig,changeCloudConfig,openCloudAuth,startCloudAuth,pollCloudAuth,checkCloudAuth,submitCloudAuthCode,cancelCloudAuth,renderCloudAuth,setFnosApi(fn){fnosApi=fn;},setConfigApi(fn){configApi=fn;},setAuthApi(fn){authApi=fn;},setApi(fn){api=(path,options)=>path==='/api/cloud/fnos'||path==='/api/cloud/fnos/check'?fnosApi(path,options):path==='/api/cloud/config'||path==='/api/cloud/fnos/bind'||path==='/api/cloud/fnos/mapping'?configApi(path,options):path.startsWith('/api/cloud/auth/')?authApi(path,options):fn(path,options);}};`);
const scheduled=[];const stored=[];
const context={crypto:require('node:crypto').webcrypto,document,window:{addEventListener(){}},location:{origin:'http://test.invalid',hash:'#cloud',pathname:'/',search:''},history:{replaceState(){}},sessionStorage:{setItem(...args){stored.push(args);},getItem(){return null;},removeItem(){}},URL,URLSearchParams,AbortController,setTimeout:(fn,ms)=>{const item={fn,ms,cancelled:false};scheduled.push(item);return item;},clearTimeout:item=>{if(item)item.cancelled=true;},console};
context.globalThis=context;vm.runInNewContext(source,context);
const app=context.testApp;const node=id=>ids.get(id);
const flush=async()=>{for(let n=0;n<8;n++)await Promise.resolve();};
const valid={id:'baidu',name:'百度网盘',username:'示例用户',auth_state:'valid',authenticated:true,checked_at:'2026-01-01T00:00:00Z',expires_at:'2026-02-01T00:00:00Z',token_expires_in:'30 天',remote_state:'ok',membership:{label:'超级会员（SVIP）',is_svip:true,entitlement_status:'known',nas_supported:null},quota:{total_bytes:4096,used_bytes:1024,free_bytes:3072},error:null,client:{name:'bdpan',expected_version:'3.9.0'}};
function session(){app.state.authenticated=true;app.state.token='synthetic-session-key';app.state.sessionSeq+=1;app.state.page='cloud';}
async function deliver(account,force=false){app.setApi(async(path,options)=>{assert.equal(path,force?'/api/cloud/baidu/check':'/api/cloud/accounts');assert.equal(options.lockOnUnauthorized,false);if(force){assert.equal(options.method,'POST');assert.deepEqual(Object.keys(options.body),[]);}return force?account:{items:[account]};});await app.loadCloudAccounts(force);}
(async()=>{
 session();app.bindEvents();
 assert.equal(navigation.some(item=>item.dataset.page==='cloud'),true);
 await deliver(valid);
 assert.match(node('cloud-auth-state').textContent,/授权有效/);
 assert.equal(node('cloud-username').textContent,'示例用户');assert.match(node('cloud-membership').textContent,/SVIP/);
 assert.match(node('cloud-remote-state').textContent,/访问正常/);assert.match(node('cloud-expires-at').textContent,/2026/);
 assert.match(node('cloud-token-remaining').textContent,/检测时/);assert.equal(node('cloud-quota').hidden,false);assert.equal(node('cloud-quota-progress').value,25);
 assert.equal(node('cloud-check-button').disabled,false);assert.equal(node('cloud-page-error').hidden,true);
 assert(scheduled.some(item=>item.ms===60000&&!item.cancelled));assert.equal(stored.length,0);
 assert.match(html,/CLI 与 NAS 权益分开/);assert.match(html,/不是会员到期时间/);
 await deliver({...valid,username:'<img src=x onerror=alert(1)>'},true);
 assert.equal(node('cloud-username').textContent,'<img src=x onerror=alert(1)>');assert.equal(node('cloud-username').querySelectorAll('img').length,0);
 await deliver({...valid,auth_state:'expired',authenticated:false,remote_state:'not_checked',quota:null});
 assert.match(node('cloud-auth-state').textContent,/授权已过期/);assert.equal(node('cloud-quota').hidden,true);
 assert.match(node('cloud-account-description').textContent,/重新授权/);
 await deliver({...valid,quota:{total_bytes:0,used_bytes:0,free_bytes:0}});assert.equal(node('cloud-quota').hidden,false);assert.equal(node('cloud-quota-progress').value,0);
 await deliver({...valid,quota:{total_bytes:100,used_bytes:40,free_bytes:80}});assert.equal(node('cloud-quota').hidden,false);assert.equal(node('cloud-quota-progress').value,40);
 await deliver({...valid,quota:{total_bytes:100,used_bytes:150,free_bytes:0}});assert.equal(node('cloud-quota').hidden,false);assert.equal(node('cloud-used-space').textContent,'150 B');assert.equal(node('cloud-quota-progress').value,100);assert.match(node('cloud-auth-state').textContent,/授权有效/);assert.match(node('cloud-remote-state').textContent,/访问正常/);
 await deliver({...valid,quota:{total_bytes:100,used_bytes:0,free_bytes:101}});assert.equal(node('cloud-quota').hidden,true);
 await deliver({...valid,auth_state:'unknown',authenticated:null,remote_state:'not_checked',membership:{label:'暂未识别'},error:null});
 assert.match(node('cloud-auth-state').textContent,/待确认/);assert.doesNotMatch(node('cloud-auth-state').textContent,/过期/);
 await deliver({...valid,remote_state:'failed',error:'a remote connectivity failure'});
 assert.match(node('cloud-auth-state').textContent,/授权有效/);assert.match(node('cloud-remote-state').textContent,/检测失败/);
 await deliver(valid);
 app.setApi(async()=>{throw new Error('private raw error must not be displayed');});await app.loadCloudAccounts(true);
 assert.equal(node('cloud-username').textContent,'示例用户');assert.match(node('cloud-auth-state').textContent,/待确认/);
 assert.match(node('cloud-account-description').textContent,/上次/);assert.match(node('cloud-membership-note').textContent,/上次/);
 assert.doesNotMatch(node('cloud-page-error').textContent,/private/);assert.equal(node('cloud-check-button').disabled,false);
 await deliver({...valid,username:null,auth_state:'unknown',authenticated:null,error:'bad response'});
 assert.equal(node('cloud-username').textContent,'示例用户');assert.match(node('cloud-account-description').textContent,/上次/);
 const denied=new Error('denied');denied.httpStatus=403;
 app.setApi(async()=>{throw denied;});await app.loadCloudAccounts(true);
 assert.match(node('cloud-page-error').textContent,/无权读取/);assert.equal(app.state.authenticated,true);
 await deliver(valid,true);assert.equal(node('cloud-page-error').hidden,true);assert.equal(app.state.cloudStale,false);
 await deliver({...valid,username:null,auth_state:'not_authorized',authenticated:false,expires_at:null,token_expires_in:null,membership:{label:'暂未识别'},quota:null,remote_state:'not_checked'});
 assert.match(node('cloud-username').textContent,/还没有/);assert.doesNotMatch(node('cloud-username').textContent,/示例用户/);
 assert.match(node('cloud-auth-state').textContent,/尚未授权/);

 // Page work is lazy, coalesced, and does not hold the independent jobs poll.
 let resolveCloud,calls=0,jobsCalls=0;
 app.setApi(async(path)=>{if(path==='/api/cloud/accounts'){calls++;return await new Promise(r=>resolveCloud=r);}if(path==='/api/jobs'){jobsCalls++;return {items:[]};}throw Error('unexpected request');});
 const pending=app.loadCloudAccounts();await flush();assert.equal(node('cloud-check-button').disabled,true);
 const duplicate=app.loadCloudAccounts(true);await flush();assert.equal(calls,1);
 await app.pollJobs();await app.pollJobs();assert.equal(jobsCalls,2);
 resolveCloud({items:[valid]});await Promise.all([pending,duplicate]);assert.equal(app.state.cloudRequest,null);
 assert.equal(node('cloud-check-button').disabled,false);

 // A request from a page that has been left cannot update data or lock a session.
 let resolveOld,resolveNew,oldReject;let requestCount=0;
 app.setApi(async()=>await new Promise((resolve,reject)=>{requestCount++;if(requestCount===1){resolveOld=resolve;oldReject=reject;}else resolveNew=resolve;}));
 const oldPage=app.loadCloudAccounts();await flush();
 app.showPage('jobs');assert.equal(app.state.cloudRequest,null);assert.equal(app.state.cloudTimer,null);
 app.showPage('cloud');await flush();const current=app.state.cloudRequest;assert(current);
 const stale401=new Error('stale denied');stale401.httpStatus=401;oldReject(stale401);await oldPage;
 assert.equal(app.state.authenticated,true);assert.equal(app.state.cloudRequest,current);assert.equal(app.state.cloudLoading,true);
 resolveNew({items:[{...valid,username:'当前页面账号'}]});await current;assert.equal(node('cloud-username').textContent,'当前页面账号');

 // Same-token login generations remain isolated, including rejected old requests.
 requestCount=0;
 app.setApi(async()=>await new Promise((resolve,reject)=>{requestCount++;if(requestCount===1){resolveOld=resolve;oldReject=reject;}else resolveNew=resolve;}));
 const oldSession=app.loadCloudAccounts();await flush();app.lockApp();
 assert.equal(app.state.cloudAccount,null);assert.equal(app.state.cloudRequest,null);assert.equal(node('cloud-check-button').disabled,false);
 session();const newSession=app.loadCloudAccounts();await flush();const newRequest=app.state.cloudRequest;
 resolveOld({items:[{...valid,username:'旧会话账号'}]});await oldSession;
 assert.equal(app.state.cloudAccount,null);assert.equal(app.state.cloudRequest,newRequest);assert.equal(app.state.cloudLoading,true);
 resolveNew({items:[valid]});await newSession;assert.equal(node('cloud-username').textContent,'示例用户');
 app.setApi(async()=>{const error=new Error('unauthorized');error.httpStatus=401;throw error;});await app.loadCloudAccounts(true);
 assert.equal(app.state.authenticated,false);assert.equal(app.state.cloudAccount,null);assert.equal(app.state.cloudRequest,null);
 session();await deliver(valid);assert.equal(node('cloud-username').textContent,'示例用户');
 app.state.status={download:{authenticated:null}};app.renderStatus();assert.equal(node('download-auth-state').textContent,'待检测');
 app.state.status={download:{authenticated:false}};app.renderStatus();assert.equal(node('download-auth-state').textContent,'需要授权');
 // fnOS has independent connection, account, entitlement and mapping states.
 const fnos={id:'fnos',configured:true,auth_state:'valid',username:'飞牛示例用户',nas_member:true,membership_label:'NAS 会员',checked_at:'2026-01-01T01:02:00Z',error:null,host:'http://nas.invalid:5666',remote_root:'/downloads/playshelf',download_backend:'fnos',verified_mapping:true};
 async function deliverFnos(account,force=false){app.setFnosApi(async(path,options)=>{assert.equal(path,force?'/api/cloud/fnos/check':'/api/cloud/fnos');assert.equal(options.lockOnUnauthorized,false);if(force){assert.equal(options.method,'POST');assert.deepEqual(Object.keys(options.body),[]);}return account;});await deliver(valid,force);}
 assert.match(node('fnos-auth-state').textContent,/未配置/);
 await deliverFnos(fnos,true);
 assert.equal(node('fnos-username').textContent,'飞牛示例用户');assert.match(node('fnos-auth-state').textContent,/授权有效/);
 assert.match(node('fnos-membership').textContent,/NAS 会员/);assert.equal(node('fnos-mapping-state').textContent,'已核验');
 assert.equal(node('fnos-download-backend').textContent,'飞牛官方百度应用');assert.equal(node('fnos-host').textContent,fnos.host);assert.equal(node('fnos-remote-root').textContent,fnos.remote_root);
 assert.match(node('fnos-checked-at').textContent,/2026/);assert.match(node('cloud-account-description').textContent,/自己的文件/);
 assert.equal(node('fnos-page-error').hidden,true);assert.doesNotMatch(html,/<input[^>]+(?:fnos-password|fnos-token|fnos-username)/);
 await deliverFnos({...fnos,nas_member:null,membership_label:null,verified_mapping:false});
 assert.match(node('fnos-membership').textContent,/待确认/);assert.match(node('fnos-mapping-state').textContent,/暂不可选用/);
 await deliverFnos({...fnos,nas_member:false,membership_label:null});assert.match(node('fnos-membership').textContent,/未检测到/);
 await deliverFnos({...fnos,username:'<img src=x onerror=alert(1)>',membership_label:'<script>unsafe</script>'});
 assert.equal(node('fnos-username').textContent,'<img src=x onerror=alert(1)>');assert.equal(node('fnos-username').querySelectorAll('img').length,0);assert.equal(node('fnos-membership').querySelectorAll('script').length,0);
 await deliverFnos(fnos);
 app.setFnosApi(async()=>{throw new Error('token=private-fnos-value');});await deliver(valid,true);
 assert.match(node('cloud-auth-state').textContent,/授权有效/);assert.match(node('fnos-auth-state').textContent,/待确认/);
 assert.equal(node('fnos-username').textContent,'飞牛示例用户');assert.match(node('fnos-account-description').textContent,/上次/);assert.doesNotMatch(node('fnos-page-error').textContent,/private-fnos|token=/);
 await deliverFnos({...fnos,auth_state:'unknown',username:null,error:'private raw'});assert.match(node('fnos-account-description').textContent,/上次/);
 await deliverFnos({...fnos,auth_state:'not_authorized',username:null,nas_member:null,membership_label:null});assert.match(node('fnos-username').textContent,/应用中授权/);assert.match(node('fnos-auth-state').textContent,/尚未授权/);
 await deliverFnos({...fnos,configured:false,auth_state:'not_checked',username:null,nas_member:null,membership_label:null,verified_mapping:false,host:null,remote_root:null});assert.match(node('fnos-auth-state').textContent,/未配置/);assert.equal(node('fnos-host').textContent,'未配置');

 // A slow old fnOS request never changes the returned page or a new login.
 let rejectOldFnos,resolveNewFnos,fnosCalls=0;
 app.setFnosApi(async()=>await new Promise((resolve,reject)=>{if(++fnosCalls===1)rejectOldFnos=reject;else resolveNewFnos=resolve;}));
 app.setApi(async(path)=>path==='/api/cloud/baidu/check'?valid:{items:[valid]});
 const oldFnosPage=app.loadCloudAccounts();await flush();app.showPage('jobs');app.showPage('cloud');await flush();const currentFnosPage=app.state.cloudRequest;
 const oldFnos401=new Error('old auth');oldFnos401.httpStatus=401;rejectOldFnos(oldFnos401);await oldFnosPage;
 assert.equal(app.state.authenticated,true);assert.equal(app.state.cloudRequest,currentFnosPage);
 resolveNewFnos(fnos);await currentFnosPage;assert.equal(node('fnos-username').textContent,'飞牛示例用户');
 let resolveOldFnos;fnosCalls=0;
 app.setFnosApi(async()=>await new Promise(resolve=>{if(++fnosCalls===1)resolveOldFnos=resolve;else resolveNewFnos=resolve;}));
 const oldFnosSession=app.loadCloudAccounts();await flush();app.lockApp();session();const newFnosSession=app.loadCloudAccounts();await flush();
 resolveOldFnos({...fnos,username:'旧飞牛账号'});await oldFnosSession;assert.equal(app.state.fnosAccount,null);
 resolveNewFnos(fnos);await newFnosSession;assert.equal(node('fnos-username').textContent,'飞牛示例用户');
 app.setFnosApi(async()=>{const error=new Error('denied');error.httpStatus=401;throw error;});await app.loadCloudAccounts();
 assert.equal(app.state.authenticated,false);assert.equal(app.state.fnosAccount,null);assert.equal(app.state.cloudRequest,null);

 // The old settings form must not overwrite a newer cloud download choice.
 session();app.state.page='settings';
 const settings={ps5_addr:'192.0.2.5',download_root:'/downloads',download_subdir:'games',retain_hours:24,auto_cleanup:true,console_cleanup_roots:['/data/ps5-store'],download_backend:'bdpan',fnos_available:false};
 let savedSettings=null,settingsCalls=0;
 app.setApi(async(path,options)=>{if(path==='/api/status')return {};assert.equal(path,'/api/settings');settingsCalls++;if(options?.method==='POST'){savedSettings=options.body;return {...settings,...options.body,fnos_available:true};}return settings;});
 await app.loadSettings();
 node('download-backend').value='fnos';await app.saveSettings({preventDefault(){}});await flush();
 assert.equal(Object.hasOwn(savedSettings,'download_backend'),false);assert.equal(savedSettings.ps5_addr,settings.ps5_addr);assert.equal(savedSettings.download_subdir,'games');assert.equal(savedSettings.retain_hours,24);assert.equal(savedSettings.auto_cleanup,true);assert.equal(savedSettings.console_cleanup_roots[0],'/data/ps5-store');
 assert.equal(node('save-settings-button').disabled,false);
 app.setApi(async()=>{throw new Error('服务端拒绝：映射尚未核验');});await app.saveSettings({preventDefault(){}});assert.match(node('settings-feedback').textContent,/服务端拒绝/);assert.equal(node('save-settings-button').disabled,false);
 let resolveSettings;app.setApi(async()=>await new Promise(resolve=>resolveSettings=resolve));const staleSettings=app.loadSettings();await flush();app.lockApp();session();resolveSettings({...settings,download_backend:'fnos'});await staleSettings;assert.equal(app.state.settings,null);

 // Account configuration is explicit. Unsupported channels stay unavailable,
 // and edits are not lost to a status refresh or an old response.
 app.setApi(async(path)=>path==='/api/cloud/baidu/check'?valid:{items:[valid]});app.setFnosApi(async()=>fnos);
 let config=structuredClone(configFixture),configWrites=[];
 app.setConfigApi(async(path,options)=>{if(options?.method==='POST'){configWrites.push({path,body:options.body});if(options.body.provider)config.providers[0].default_channel=options.body.default_channel;if(options.body.fnos)config.fnos={...options.body.fnos};}return structuredClone(config);});
 await app.loadCloudAccounts();
 assert.equal(node('download-backend-fnos').disabled,false);assert.equal(node('cloud-channel-save').disabled,false);
 assert.match(node('cloud-quark-channels').textContent,/待接入/);assert.doesNotMatch(node('cloud-quark-channels').textContent,/已接入/);assert.match(node('cloud-115-channels').textContent,/待接入/);
 assert.equal(node('fnos-address-input').value,config.fnos.address);assert.equal(node('fnos-bound-account').textContent,'123456');
 assert.match(html,/fnos-mapping-input[^>]+readonly/);assert.doesNotMatch(html,/<input[^>]+(?:fnos-password|fnos-token|expected-uk)/);
 node('download-backend').value='windows';await app.saveCloudChannel({preventDefault(){}});assert.equal(configWrites.length,0);assert.match(node('cloud-channel-feedback').textContent,/尚未接入/);
 app.state.fnosAccount={...fnos,verified_mapping:false};app.renderCloudConfiguration();node('download-backend').value='fnos';await app.saveCloudChannel({preventDefault(){}});assert.equal(configWrites.length,0);
 app.state.fnosAccount=fnos;app.renderCloudConfiguration();node('download-backend').value='fnos';await node('download-backend').fire('change');await app.saveCloudChannel({preventDefault(){}});await flush();
 assert.equal(configWrites.length,1);assert.equal(configWrites[0].body.provider,'baidu');assert.equal(configWrites[0].body.default_channel,'fnos');assert.equal(node('cloud-channel-feedback').textContent,'配置已保存');
 node('fnos-address-input').value='https://edited.invalid:5667';await node('fnos-address-input').fire('input');await app.loadCloudAccounts();
 assert.equal(node('fnos-address-input').value,'https://edited.invalid:5667');assert.equal(node('cloud-fnos-authorize').disabled,true);
 await app.saveFnosConfig({preventDefault(){}});await flush();assert.equal(configWrites[1].body.fnos.address,'https://edited.invalid:5667');assert.equal(app.state.cloudConfigDirty,false);
 await node('fnos-bind-button').fire('click');await flush();assert.equal(configWrites.at(-1).path,'/api/cloud/fnos/bind');assert.deepEqual(Object.keys(configWrites.at(-1).body),[]);
 await node('fnos-mapping-button').fire('click');await flush();assert.equal(configWrites.at(-1).path,'/api/cloud/fnos/mapping');
 config.busy=true;await app.loadCloudAccounts();const beforeBusy=configWrites.length;await app.saveFnosConfig({preventDefault(){}});assert.equal(configWrites.length,beforeBusy);assert.equal(node('cloud-busy-note').hidden,false);assert.equal(node('cloud-baidu-authorize').disabled,true);
 config.busy=false;await app.loadCloudAccounts();
 let resolveConfig;app.setConfigApi(async()=>await new Promise(resolve=>resolveConfig=resolve));const oldConfigPage=app.loadCloudAccounts();await flush();app.showPage('jobs');resolveConfig({...config,fnos:{address:'https://old.invalid'},busy:false});await oldConfigPage;assert.notEqual(app.state.cloudConfig.fnos.address,'https://old.invalid');
 app.state.page='cloud';app.setConfigApi(async()=>structuredClone(config));await app.loadCloudAccounts();

 // No auth request happens until the user explicitly checks the safety notice.
 // Baidu is browser completion; fnOS alone accepts a one-time code.
 const authRequests=[];let authReply={id:'auth-000000000001',channel:'bdpan',state:'awaiting_browser',url:'https://auth.example.invalid/authorize',message:'请完成官方授权',expires_at:'2026-12-01T00:00:00Z'};
 app.setAuthApi(async(path,options)=>{authRequests.push({path,options});return {...authReply};});
 app.openCloudAuth('bdpan');assert.equal(node('cloud-auth-dialog').open,true);assert.equal(node('cloud-auth-accepted').checked,false);
 await app.startCloudAuth();assert.equal(authRequests.length,0);
 node('cloud-auth-accepted').checked=true;await node('cloud-auth-accepted').fire('change');await app.startCloudAuth();
 assert.equal(authRequests.length,1);assert.equal(authRequests[0].options.body.accepted,true);assert.equal(authRequests[0].options.body.channel,'bdpan');assert.equal(node('cloud-auth-link').getAttribute('href'),authReply.url);assert.equal(node('cloud-auth-code-form').hidden,true);assert.equal(node('cloud-auth-check').hidden,false);
 assert.match(html,/已在百度完成授权，检查一次/);assert.match(node('cloud-auth-description').textContent,/完成授权.*检查一次/);
 assert(scheduled.some(item=>item.ms===5000&&!item.cancelled));
 // Background refresh only observes the session. Claiming the authorization
 // requires the explicit check button, and duplicate clicks cannot send twice.
 await app.pollCloudAuth();assert.equal(authRequests.at(-1).path,'/api/cloud/auth/auth-000000000001');assert.equal(authRequests.at(-1).options.method,undefined);
 const pendingRefresh=app.state.cloudAuthTimer;await pendingRefresh.fn();await flush();assert.equal(authRequests.at(-1).options.method,undefined);assert.equal(authRequests.filter(x=>x.path.endsWith('/check')).length,0);
 let releaseAuthCheck;app.setAuthApi(async(path,options)=>{authRequests.push({path,options});return await new Promise(resolve=>releaseAuthCheck=resolve);});
 const checking= node('cloud-auth-check').fire('click');await flush();assert.equal(node('cloud-auth-check').disabled,true);
 assert.equal(authRequests.at(-1).path,'/api/cloud/auth/auth-000000000001/check');assert.equal(authRequests.at(-1).options.method,'POST');assert.deepEqual(Object.keys(authRequests.at(-1).options.body),[]);
 const beforeDuplicate=authRequests.length;await app.checkCloudAuth();await node('cloud-auth-check').fire('click');assert.equal(authRequests.length,beforeDuplicate);
 releaseAuthCheck({...authReply,state:'checking',inflight:true});await checking;assert.equal(node('cloud-auth-check').hidden,true);assert.equal(node('cloud-auth-check').disabled,true);assert.match(node('cloud-auth-status').textContent,/正在核验授权/);
 await app.checkCloudAuth();assert.equal(authRequests.length,beforeDuplicate);
 app.setAuthApi(async(path,options)=>{authRequests.push({path,options});return {...authReply};});
 authReply={...authReply,state:'succeeded',url:null};await app.pollCloudAuth();await flush();assert.match(node('cloud-auth-status').textContent,/已完成/);assert.equal(node('cloud-auth-link').getAttribute('href'),undefined);assert.equal(app.state.cloudAuthTimer,null);
 await app.checkCloudAuth();assert.equal(authRequests.filter(x=>x.path.endsWith('/check')).length,1);
 node('cloud-auth-dialog').close();app.openCloudAuth('fnos');assert.equal(node('cloud-auth-accepted').checked,false);
 authReply={id:'auth-000000000002',channel:'fnos',state:'awaiting_code',url:'http://nas.invalid:5666/oauth',message:'输入飞牛页面提供的授权码'};
 node('cloud-auth-accepted').checked=true;await app.startCloudAuth();assert.equal(node('cloud-auth-code-form').hidden,false);assert.equal(node('cloud-auth-check').hidden,true);
 const beforeFnosCheck=authRequests.length;await app.checkCloudAuth();assert.equal(authRequests.length,beforeFnosCheck);assert.equal(node('cloud-auth-check').disabled,true);
 node('cloud-auth-code').value='one-use-code';authReply={...authReply,state:'checking',url:null};await app.submitCloudAuthCode({preventDefault(){}});assert.equal(node('cloud-auth-code').value,'');assert.equal(authRequests.at(-1).path,'/api/cloud/auth/auth-000000000002/code');assert.equal(authRequests.at(-1).options.body.code,'one-use-code');assert.equal(node('cloud-auth-code-form').hidden,true);assert.match(node('cloud-auth-status').textContent,/正在核验授权/);
 authReply={...authReply,state:'cancelled'};await app.cancelCloudAuth();assert.equal(authRequests.at(-1).path,'/api/cloud/auth/auth-000000000002/cancel');assert.equal(app.state.cloudAuthTimer,null);
 node('cloud-auth-dialog').close();app.openCloudAuth('fnos');node('cloud-auth-accepted').checked=true;
 authReply={id:'auth-000000000003',channel:'fnos',state:'awaiting_code',url:'javascript:alert(1)',message:'<img src=x onerror=alert(1)>'};await app.startCloudAuth();assert.equal(node('cloud-auth-link').hidden,true);assert.equal(node('cloud-auth-link').getAttribute('href'),undefined);assert.match(node('cloud-auth-error').textContent,/地址无效/);assert.equal(node('cloud-auth-message').querySelectorAll('img').length,0);
 let rejectOldAuth;app.setAuthApi(async()=>await new Promise((resolve,reject)=>rejectOldAuth=reject));const oldAuth=app.pollCloudAuth();await flush();app.lockApp();session();const staleAuthError=new Error('old unauthorized');staleAuthError.httpStatus=401;rejectOldAuth(staleAuthError);await oldAuth;assert.equal(app.state.authenticated,true);assert.equal(app.state.cloudAuth,null);assert.equal(node('cloud-auth-code').value,'');assert.equal(node('cloud-auth-accepted').checked,false);

 // Refreshing a page with pending authorization recovers the server's public
 // session. It can still be continued/cancelled while other changes are locked.
 config.active_auth={id:'auth-000000000004',channel:'fnos',state:'awaiting_code',url:'https://nas.invalid/oauth',message:'继续当前授权'};config.busy=true;
 await app.loadCloudAccounts();assert.equal(app.state.cloudAuth.id,config.active_auth.id);assert.equal(node('cloud-fnos-authorize').disabled,false);assert.equal(node('cloud-fnos-authorize').textContent,'继续飞牛授权');assert.equal(node('fnos-config-save').disabled,true);
 app.openCloudAuth('fnos');assert.equal(node('cloud-auth-dialog').open,true);assert.equal(node('cloud-auth-code-form').hidden,false);
 node('cloud-auth-code').value='never-submit';node('cloud-auth-dialog').close();assert.equal(node('cloud-auth-code').value,'');assert.equal(app.state.cloudAuthTimer,null);
 app.openCloudAuth('fnos');assert.equal(node('cloud-auth-dialog').open,true);
 app.setAuthApi(async()=>{config.active_auth=null;config.busy=false;return {id:'auth-000000000004',channel:'fnos',state:'cancelled'};});await app.cancelCloudAuth();await flush();assert.equal(node('fnos-config-save').disabled,false);
 node('cloud-auth-dialog').close();config.locked_channels=['fnos','bdpan'];await app.loadCloudAccounts();assert.equal(node('fnos-config-save').disabled,true);assert.equal(node('cloud-baidu-authorize').disabled,true);assert.equal(node('cloud-channel-save').disabled,false);
 config.locked_channels=[];await app.loadCloudAccounts();
 app.state.cloudAuth={id:'auth-000000000005',channel:'fnos',state:'awaiting_code',url:'https://nas.invalid/oauth'};app.state.cloudAuthChannel='fnos';app.openCloudAuth('fnos');
 app.setAuthApi(async()=>{const error=new Error('session no longer exists');error.httpStatus=404;throw error;});await app.pollCloudAuth();await flush();assert.equal(app.state.cloudAuth.state,'failed');assert.match(node('cloud-auth-message').textContent,/服务已重启/);assert.equal(node('cloud-auth-link').hidden,true);assert.equal(app.state.cloudAuthTimer,null);node('cloud-auth-dialog').close();

 // An old config GET cannot overwrite a completed POST, and a save result
 // from the previous login cannot populate the next administrator session.
 const priorConfig=structuredClone(config);let resolveOldConfig;
 app.setConfigApi(async(path,options)=>{if(options?.method==='POST'){config.providers[0].default_channel=options.body.default_channel;return structuredClone(config);}return await new Promise(resolve=>resolveOldConfig=resolve);});
 const oldConfigRead=app.loadCloudAccounts();await flush();node('download-backend').value='bdpan';await node('download-backend').fire('change');await app.saveCloudChannel({preventDefault(){}});resolveOldConfig(priorConfig);await oldConfigRead;assert.equal(app.state.cloudConfig.providers[0].default_channel,'bdpan');
 let resolveOldSave;app.setConfigApi(async()=>await new Promise(resolve=>resolveOldSave=resolve));const oldConfigSave=app.saveFnosConfig({preventDefault(){}});await flush();app.lockApp();session();resolveOldSave({...config,fnos:{...config.fnos,address:'https://stale-config.invalid'}});await oldConfigSave;assert.equal(app.state.cloudConfig,null);assert.equal(node('fnos-address-input').value,'');
 assert.equal((html.match(/id="download-backend"/g)||[]).length,1);assert(html.indexOf('id="download-backend"')<html.indexOf('id="page-settings"'));

 app.state.jobs=[{id:'fnos-job',title:'测试下载',phase:'downloading',mode:'download',download_backend:'fnos',download:{bytes:10,total_bytes:100,percent:10}}];app.renderJobs();assert.match(node('job-list').textContent,/飞牛百度 → NAS/);
 app.state.jobs[0].download_backend='bdpan';app.renderJobs();assert.doesNotMatch(node('job-list').textContent,/飞牛百度 → NAS/);assert.match(node('job-list').textContent,/百度 → NAS/);
 const verificationJob = app.state.jobs[0];
 verificationJob.verification = {operation:'package_integrity', state:'hashing', bytes:512, total_bytes:1024, percent:50};
 app.renderJobs();
 assert.match(node('job-list').textContent,/PFS 镜像数据块.*50\.0%.*512 B \/ 1 KB/);
 assert.doesNotMatch(node('job-list').textContent,/镜像数据块已读完|完整性校验已通过/);
 Object.assign(verificationJob.verification,{bytes:99999,total_bytes:100000,percent:100});
 app.renderJobs();
 assert.match(node('job-list').textContent,/PFS 镜像数据块.*99\.9%/);
 assert.doesNotMatch(node('job-list').textContent,/镜像数据块已读完/);
 Object.assign(verificationJob.verification,{bytes:100000,percent:100});
 app.renderJobs();
 assert.match(node('job-list').textContent,/镜像数据块已读完，正在核对包内校验表/);
 assert.doesNotMatch(node('job-list').textContent,/完整性校验已通过/);
 verificationJob.verification.state='failed';
 app.renderJobs();
 assert.match(node('job-list').textContent,/校验失败/);
 assert.doesNotMatch(node('job-list').textContent,/正在核对包内校验表|完整性校验已通过/);
 verificationJob.verification.state='completed';
 verificationJob.verification_method='package_integrity';
 app.renderJobs();
 assert.match(node('job-list').textContent,/安装包内部完整性校验已通过/);
 assert.doesNotMatch(node('job-list').textContent,/正在核对包内校验表|MD5/);
 delete verificationJob.verification;
 app.renderJobs();
 assert.match(node('job-list').textContent,/安装包内部完整性校验已通过/);
 delete verificationJob.verification_method;
 app.state.jobs[0]={...app.state.jobs[0],download_backend:'fnos',phase:'cancelling',can_cancel:false};app.state.jobFilter='active';app.renderJobs();
 assert.match(node('job-list').textContent,/正在取消/);assert.match(node('job-list').textContent,/确认飞牛远端下载已停止/);assert.doesNotMatch(node('job-list').textContent,/安装请求已提交/);assert.equal(node('jobs-active-count').textContent,'01');assert.equal(node('job-list').querySelectorAll('button').filter(x=>x.textContent==='取消').length,0);
 assert.equal(stored.length,0);
 console.log('Cloud account UI checks passed: account status, supported channels, config editing/binding/mapping, explicit auth consent, browser/code/cancel flows, stale-request isolation and per-job progress.');
})().catch(error=>{console.error(error);process.exitCode=1;});
