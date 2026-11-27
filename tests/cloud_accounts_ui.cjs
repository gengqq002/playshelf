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
source=source.replace('  boot();',`  globalThis.testApp={state,bindEvents,renderCloudAccounts,loadCloudAccounts,resetCloudAccounts,lockApp,showPage,pollJobs,loadJobs,renderStatus,setApi(fn){api=fn;}};`);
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
 assert.match(html,/NAS 会员尚未接入/);assert.match(html,/不是会员到期时间/);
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
 assert.equal(stored.length,0);
 console.log('Cloud account UI checks passed: account/status/expiry, remote failure distinction, stale display, safe text, check coalescing, independent jobs, page/session isolation and authorization recovery.');
})().catch(error=>{console.error(error);process.exitCode=1;});
