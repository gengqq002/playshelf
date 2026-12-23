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
let source=fs.readFileSync('web/app.js','utf8');source=source.replace('  boot();',`  globalThis.testApp = {state,bindEvents,renderCatalog,renderVariants,openVariants,gameVariants,variantMatches,catalogSearchTerms,clearCatalogFilters,renderFiles,updateSelection,createJob,renderJobs,openPackageChoice,submitPackageChoice,openPasswordRetry,submitPasswordRetry,jobAction,progressData,installationLabel,loadJobs,poll,pollJobs,refreshJobTimes,currentJobWork,renderJobsSync,lockApp,setApi(fn){api=fn;},stubLoads(){loadJobs=async()=>{};showPage=()=>{};}};`);
let now=Date.now(); const scheduled=[]; const context={Date:class extends Date { static now(){return now;} },crypto:require('node:crypto').webcrypto,document,window:{addEventListener(){}},location:{origin:'http://test.invalid',hash:'',pathname:'/',search:''},history:{replaceState(){}},sessionStorage:{setItem(){},getItem(){return null;},removeItem(){}},URL,URLSearchParams,AbortController,setTimeout:(fn,ms)=>{scheduled.push({fn,ms});return scheduled.length;},clearTimeout(){},console};context.globalThis=context;vm.runInNewContext(source,context);
const app=context.testApp;app.state.authenticated=true;app.state.token='test-token';
const byId=id=>ids.get(id);
const variant=(id,title,status='unknown',extra={})=>({id,title,format_status:status,package_formats:status==='supported'?['PKG']:[],provider:'baidu',share_url:`https://pan.baidu.com/s/1Synthetic${id}`,share_pwd:'',...extra});
const game=(id,title,entry,platform='待识别')=>({id,title,platform,variants:[entry],title_ids:[],package_formats:entry.package_formats,format_status:entry.format_status,unknown_count:entry.format_status==='unknown'?1:0,unsupported_count:entry.format_status==='unsupported'?1:0});
const manual=game('manual','模拟人生',variant('manual','模拟人生','unknown',{is_manual_resource:true}));
const siteUnknown=game('unknown','另一款游戏 Example Game',variant('unknown','另一款游戏 Example Game','unknown',{title_id:'CUSA12345'}),'PS4');
const supported=game('supported','模拟人生 The Sims 4',variant('supported','模拟人生 The Sims 4','supported',{variant_title_id:'CUSA09209'}),'PS4');
const unsupported=game('unsupported','模拟人生 Unsupported',variant('unsupported','模拟人生 Unsupported','unsupported',{is_manual_resource:true}),'PS5');
const cards=()=>byId('catalog-grid').querySelectorAll('.game-card');
function reset(){app.state.query='';app.state.platform='all';app.state.formatFilter='all';app.state.showUnknown=false;app.state.catalogPage=1;app.state.games=[manual,siteUnknown,supported,unsupported];app.state.catalog=app.state.games.flatMap(g=>g.variants);app.state.catalogCounts={unknown:2,unsupported:1};app.renderCatalog();}
function search(text){app.state.query=text;app.renderCatalog();return cards();}
(async()=>{
 reset();assert.equal(cards().length,2,'manual unknown stays visible without globally revealing unknown collected resources');
 assert.equal(cards()[0].querySelector('.package-format').textContent,'格式待确认');
 assert.equal(app.variantMatches(unsupported.variants[0],'all',true),false,'manual provenance never overrides explicit unsupported format');
 assert.equal(app.variantMatches(manual.variants[0],'PKG',true),false,'unknown must not masquerade as PKG');
 assert.equal(app.variantMatches(manual.variants[0],'FPKG',true),false);
 assert.equal(search('模拟人生').length,2);assert.doesNotMatch(byId('catalog-grid').textContent,/Unsupported/);
 assert.equal(search('另一款').length,1);assert.match(byId('catalog-grid').textContent,/格式待确认/);
 app.openVariants(siteUnknown);assert.equal(byId('game-variants-list').querySelectorAll('.game-variant').length,1,'search-visible unknown remains accessible in details');
 assert.match(byId('game-variants-note').textContent,/实际安装格式需浏览文件确认/);
 search('');assert.equal(cards().length,2,'clearing query restores default filter while retaining manual items');
 app.openVariants(manual);assert.equal(byId('game-variants-list').querySelectorAll('.game-variant').length,1);

 // Both raw and variant Title IDs, English aliases, Unicode, space and links.
 assert.equal(search('cusa12345').length,1);assert.equal(cards()[0].querySelector('h2').textContent,'另一款游戏 Example Game');
 assert.equal(search('ＣＵＳＡ０９２０９').length,1);assert.equal(cards()[0].querySelector('h2').textContent,'模拟人生 The Sims 4');
 assert.equal(search('  THE\u3000SIMS   4  ').length,1);
 assert.equal(search('ＳＩＭＳ４').length,1);
 assert.equal(search('模拟　人生').length,2);
 assert.equal(search(manual.variants[0].share_url+'?pwd=example#entry').length,1);assert.equal(cards()[0].querySelector('h2').textContent,'模拟人生');
 assert.equal(search('1Syntheticunknown').length,1);
 assert.equal(search('no such synthetic title').length,0);assert.equal(byId('catalog-filter-feedback').hidden,true);

 // Unknown platforms are not guessed; filtered matches are actionable.
 reset();app.state.platform='PS5';search('模拟人生');
 assert.equal(cards().length,0);assert.equal(byId('catalog-filter-feedback').hidden,false);
 assert.match(byId('catalog-filter-feedback').textContent,/共找到 2 款匹配资源，2 款被当前平台或格式筛选隐藏/);
 assert.match(byId('catalog-grid').textContent,/匹配资源被当前筛选隐藏/);
 await byId('catalog-filter-feedback').querySelector('button').fire('click');
 assert.equal(app.state.platform,'all');assert.equal(app.state.formatFilter,'all');assert.equal(app.state.query,'模拟人生');assert.equal(cards().length,2);
 assert.equal(byId('catalog-filter-feedback').hidden,true);
 app.state.platform='PS4';search('模拟人生');assert.equal(cards().length,1);assert.match(byId('catalog-filter-feedback').textContent,/1 款被当前平台/);
 app.state.platform='all';app.state.formatFilter='FPKG';search('模拟人生');assert.equal(cards().length,0);assert.match(byId('catalog-filter-feedback').textContent,/2 款被当前平台/);
 await byId('catalog-filter-feedback').querySelector('button').fire('click');assert.equal(cards().length,2);
 app.state.formatFilter='PKG';search('模拟人生');assert.equal(cards().length,1);assert.match(byId('catalog-grid').textContent,/The Sims 4/);
 assert.match(byId('catalog-filter-feedback').textContent,/1 款被当前平台/);

 // Grouped share provenance OR is supplied by backend per variant.
 reset();const merged=game('merged','Merged resource',variant('merged','Merged resource','unknown',{is_manual_resource:true,source_name:'Resource site'}));
 app.state.games=[merged];app.state.catalog=[merged.variants[0]];app.renderCatalog();assert.equal(cards().length,1);
 merged.variants[0].is_manual_resource=false;app.renderCatalog();assert.equal(cards().length,0);
 search('Merged');assert.equal(cards().length,1);
 merged.title='<img src=x onerror=alert(1)>';merged.variants[0].title=merged.title;search('onerror');assert.equal(cards().length,1);assert.equal(byId('catalog-grid').querySelectorAll('img').length,0);
 console.log('Catalog search UI passed: manual unknown visibility, search unknown drilldown, strict unsupported/format/platform filters, filter recovery, Unicode/space/Title ID/share link search, safe rendering.');
})().catch(error=>{console.error(error);process.exitCode=1;});
