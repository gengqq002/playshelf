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


// Source auth fixtures are synthetic; tests never contact a real site or NAS.
let source=fs.readFileSync('web/app.js','utf8');
source=source.replace('  boot();',`const realApi=api;globalThis.testApp={state,bindEvents,renderSourceRun,openSourceAuth,refreshSourceCaptcha,submitSourceLogin,checkSourceAuth,logoutSource,resetSourceAuth,renderSources,sourceAuthText,sourceQuotaText,appendResourceAction,resolveSourceResource,setApi(fn){api=fn;},restoreApi(){api=realApi;},setLoadCatalog(fn){loadCatalog=fn;},setOpenShare(fn){openShare=fn;}};`);
const stored=[];
const context={document,window:{addEventListener(){}},location:{origin:'http://test.invalid',hash:'#sources',pathname:'/',search:''},history:{replaceState(){}},sessionStorage:{setItem(...args){stored.push(args);},getItem(){return null;},removeItem(){}},URL,URLSearchParams,AbortController,setTimeout(){},clearTimeout(){},console};
context.globalThis=context;vm.runInNewContext(source,context);
const app=context.testApp,node=id=>ids.get(id),submit={preventDefault(){}};
const sourceFixture={id:'source-fixture',name:'示例资源站',source_kind:'dabings',seed_urls:['https://dabings.cn/download/ps5']};
const authorized={configured:true,status:'authorized',account:{username:'example-user'},quota:{remaining:2,limit:3,used:1}};
(async()=>{
 app.state.authenticated=true;app.state.sources=[sourceFixture];app.state.sourcesLoaded=true;app.bindEvents();
 let calls=[];app.setApi(async(path,options={})=>{calls.push([path,options]);return {configured:false,status:'not_authorized'};});
 await app.openSourceAuth(sourceFixture);assert.equal(node('source-auth-dialog').open,true);assert.equal(calls.length,1);assert.match(calls[0][0],/\/auth$/);assert.equal(node('source-auth-submit').disabled,true);
 // CAPTCHA is displayed as an image, never injected into active DOM.
 app.setApi(async()=>({captcha_id:'synthetic-captcha-id',image_data_url:'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4='}));
 await app.refreshSourceCaptcha();assert.equal(node('source-auth-captcha-image').hidden,false);assert.equal(node('source-auth-submit').disabled,false);
 node('source-auth-username').value='example-user';node('source-auth-password').value='synthetic-password';node('source-auth-captcha-input').value='abcd';
 app.setApi(async(path,options)=>{assert.match(path,/\/login$/);assert.equal(options.method,'POST');assert.equal(options.lockOnUnauthorized,false);assert.equal(options.body.password,'synthetic-password');assert.equal(options.body.captcha_id,'synthetic-captcha-id');return authorized;});
 await app.submitSourceLogin(submit);assert.equal(node('source-auth-password').value,'');assert.equal(node('source-auth-captcha-input').value,'');assert.equal(app.state.sourceCaptcha,null);assert.equal(stored.length,0);assert.match(node('source-auth-status').textContent,/登录有效.*example-user/);assert.match(node('source-auth-quota').textContent,/剩余 2 次/);assert.equal(node('source-auth-logout').hidden,false);
 // A remote auth expiry must not lock the whole shop.
 app.setApi(async()=>({configured:true,status:'expired',account:{username:'example-user'}}));await app.checkSourceAuth();assert.match(node('source-auth-status').textContent,/已过期/);assert.equal(app.state.authenticated,true);
 // The real fetch wrapper must not treat a source login 401 as shop logout.
 app.setApi(async()=>({captcha_id:'new-captcha',image_data_url:'data:image/svg+xml;base64,PHN2Zz48L3N2Zz4='}));await app.refreshSourceCaptcha();
 node('source-auth-username').value='example-user';node('source-auth-password').value='wrong-synthetic-password';node('source-auth-captcha-input').value='abcd';
 context.fetch=async()=>({ok:false,status:401,json:async()=>({error:'本站登录信息或验证码无效'})});app.restoreApi();
 await app.submitSourceLogin(submit);assert.equal(app.state.authenticated,true);assert.equal(node('source-auth-dialog').open,true);assert.match(node('source-auth-error').textContent,/本站登录信息或验证码无效/);assert.equal(node('source-auth-password').value,'');
 // Unsafe CAPTCHA URL is rejected and cannot leak credentials to third parties.
 app.setApi(async()=>({captcha_id:'bad',image_data_url:'https://untrusted.invalid/captcha'}));await app.refreshSourceCaptcha();assert.equal(app.state.sourceCaptcha,null);assert.equal(node('source-auth-captcha-image').hidden,true);assert.match(node('source-auth-error').textContent,/可显示的验证码/);
 // A closed dialog ignores a late authentication response.
 let release;app.setApi(async()=>await new Promise(resolve=>{release=resolve;}));const check=app.checkSourceAuth();node('source-auth-dialog').close();release(authorized);await check;assert.equal(app.state.sourceAuthSource,null);assert.equal(node('source-auth-password').value,'');
 // Metadata listing creates a button; it never spends quota by rendering.
 const item={id:'resource-fixture',provider:'source',source_kind:'dabings',source_resolve_required:true,title:'示例游戏',source_id:'source-fixture'};
 calls=[];app.setApi(async(path,options)=>{calls.push([path,options]);return {items:[{id:item.id,provider:'baidu',share_url:'https://pan.baidu.com/s/example',title:item.title}]};});
 const actions=new Element('div');app.appendResourceAction(actions,item);assert.equal(calls.length,0);assert.match(actions.textContent,/获取下载入口/);
 let opened=null,loads=0;app.setLoadCatalog(async()=>{loads++;});app.setOpenShare(entry=>{opened=entry;});
 await actions.children[0].fire('click');assert.equal(calls.length,1);assert.equal(calls[0][0],'/api/resources/resource-fixture/resolve');assert.equal(calls[0][1].method,'POST');assert.equal(loads,1);assert.equal(opened.provider,'baidu');assert.equal(app.state.sourceResolving.size,0);
 // Multi-provider responses offer a choice instead of arbitrarily choosing a provider.
 app.setApi(async()=>({items:[{provider:'baidu',share_url:'https://pan.baidu.com/s/example'},{provider:'quark',share_url:'https://pan.quark.cn/s/example',share_pwd:'test'}]}));
 await app.resolveSourceResource(item,actions.children[0]);assert.equal(node('source-links-dialog').open,true);assert.match(node('source-links-list').textContent,/百度网盘/);assert.match(node('source-links-list').textContent,/夸克网盘/);assert.match(node('source-links-list').textContent,/提取码 test/);
 // API catalogs report resource progress, never confuse one API request with a full scan.
 const apiRun={id:'run-fixture',api_catalog:true,api_list_ready:true,status:'running',mode:'incremental',pages_fetched:1,pages_pending:0,pages_discovered:1,resources_total:238,resources_pending:218,items_examined:20,items_saved:2,items_unchanged:18,current_title:'示例处理中资源'};
 const rendered=app.renderSourceRun(apiRun,sourceFixture);
 assert.match(rendered.textContent,/20 \/ 238/);assert.match(rendered.textContent,/已检查 \/ 资源总数/);assert.match(rendered.textContent,/218待处理资源/);assert.match(rendered.textContent,/18未变化资源/);assert.match(rendered.textContent,/目录载入后仍需处理/);assert.doesNotMatch(rendered.textContent,/已发现 1 个页面|个已知详情页|同步完成/);
 const progress=rendered.querySelector('progress');assert.equal(progress.max,238);assert.equal(progress.value,20);
 const fetching=app.renderSourceRun({...apiRun,api_list_ready:false,items_examined:0,resources_total:0,status:'queued'},sourceFixture);assert.match(fetching.textContent,/等待载入资源目录/);assert.equal(fetching.querySelector('progress'),null);
 const done=app.renderSourceRun({...apiRun,status:'completed',items_examined:238,resources_pending:0,items_unchanged:236},sourceFixture,true);assert.match(done.textContent,/238 \/ 238/);assert.match(done.textContent,/同步完成/);assert.equal(done.querySelector('progress').value,238);
 const standard=app.renderSourceRun({...apiRun,api_catalog:false},sourceFixture);assert.match(standard.textContent,/已发现 1 个页面/);assert.equal(standard.querySelector('progress'),null);
 assert.equal(stored.length,0);console.log('Dabings source UI: auth, human CAPTCHA, quota, credential clearing, stale response and explicit resolve checks passed');
})().catch(error=>{console.error(error);process.exitCode=1;});
