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
let source=fs.readFileSync('web/app.js','utf8');source=source.replace('  boot();',`  globalThis.testApp = {state,bindEvents,existingBaseReused,openReuseBase,submitReuseBase,stopBaseForReuse,maybeOpenStoppedBase,renderFiles,updateSelection,createJob,renderJobs,openPackageChoice,submitPackageChoice,openPasswordRetry,submitPasswordRetry,jobAction,progressData,installationLabel,loadJobs,poll,pollJobs,refreshJobTimes,currentJobWork,renderJobsSync,lockApp,setApi(fn){api=fn;},stubLoads(){loadJobs=async()=>{};showPage=()=>{};}};`);
let now=Date.now(); const scheduled=[]; const context={Date:class extends Date { static now(){return now;} },crypto:require('node:crypto').webcrypto,document,window:{addEventListener(){}},location:{origin:'http://test.invalid',hash:'',pathname:'/',search:''},history:{replaceState(){}},sessionStorage:{setItem(){},getItem(){return null;},removeItem(){}},URL,URLSearchParams,AbortController,setTimeout:(fn,ms)=>{scheduled.push({fn,ms});return scheduled.length;},clearTimeout(){},console};context.globalThis=context;vm.runInNewContext(source,context);
const app=context.testApp;app.state.authenticated=true;app.state.token='test-token';
const byId=id=>ids.get(id);
const job={id:'base-job',plan_id:'plan-one',title:'Synthetic Game',component_role:'base',component_order:0,component_label:'Base archive',phase:'cancelled',mode:'download_install',can_use_installed_base:true,can_cancel:false,archive:{kind:'rar',volumes_count:3,downloaded_volumes:1},download:{percent:33,bytes:100,total_bytes:300},transfer:{percent:0,bytes:0,total_bytes:200}};
const eligible={title_id:'CUSA12345',title_name:'Synthetic Game',registration_verified:true,origin:'pkg',system:false,storage:'m2'};
const listing={registration_complete:true,incomplete:false,titles:[eligible,{...eligible,title_id:'CUSA11111',registration_verified:false},{...eligible,title_id:'CUSA22222',origin:'registered'},{...eligible,title_id:'CUSA33333',system:true},{...eligible,title_id:'CUSA44444',image_backed:true}]};
const reused={...job,phase:'skipped',download_skipped:true,can_use_installed_base:false,installation:{state:'existing_verified',reused:true,verdict:'reused',path:'/mnt/ext1/user/app/CUSA12345/app.pkg',medium:'M.2'}};
const plan={id:'plan-one',title:'Synthetic Game',mode:'download_install',components:[reused]};
(async()=>{
 app.state.jobs=[job];app.state.plans=[{...plan,components:[job]}];app.renderJobs();
 assert.equal(byId('job-list').querySelectorAll('button').some(x=>x.textContent==='使用已安装本体'),true);
 const calls=[];app.setApi(async(path,args)=>{calls.push({path,args});if(path==='/api/console/apps')return listing;throw new Error('unexpected');});
 await app.openReuseBase(job);assert.equal(byId('reuse-base-dialog').open,true);
 assert.equal(byId('reuse-base-list').querySelectorAll('input').length,1,'only registered package, non-system and non-mounted entries');
 assert.equal(byId('reuse-base-submit').disabled,true,'user must explicitly select the installed base');
 const radio=byId('reuse-base-list').querySelector('input');await radio.fire('change');assert.equal(byId('reuse-base-submit').disabled,false);
 app.stubLoads();app.setApi(async(path,args)=>{calls.push({path,args});return plan;});
 await app.submitReuseBase({preventDefault(){}});
 assert.equal(calls.at(-1).path,'/api/install-plans/plan-one/use-installed-base');assert.equal(calls.at(-1).args.body.title_id,'CUSA12345');
 assert.equal(byId('reuse-base-dialog').open,false);assert.equal(app.state.jobs[0].phase,'skipped');
 const card=byId('job-list').querySelector('.job-card');assert.match(card.textContent,/使用已安装本体，已跳过下载/);
 assert.equal(card.querySelectorAll('.progress-stage').filter(x=>x.classList.contains('skipped')).length,3);
 assert.equal(card.querySelectorAll('progress').length,0,'skipped download/extraction/transfer must not show fake percentages');
 assert.equal(card.querySelectorAll('.stage-value').map(x=>x.textContent).every(x=>x==='已跳过'),true);
 assert.doesNotMatch(card.textContent,/100\.0%|已下载 1/);
 assert.match(byId('job-list').querySelector('.install-plan-summary').textContent,/1 \/ 1 项完成/);
 assert.equal(byId('jobs-active-count').textContent,'00');assert.equal(byId('jobs-completed-count').textContent,'01');
 assert.match(card.textContent,/已安装本体核验通过/);
 assert.equal(card.querySelectorAll('button').length,0);

 // Unknown or incomplete inventory must never be offered for automatic reuse.
 app.state.jobs=[job];app.setApi(async()=>({...listing,registration_complete:false}));await app.openReuseBase(job);
 assert.match(byId('reuse-base-error').textContent,/不完整/);assert.equal(byId('reuse-base-list').querySelectorAll('input').length,0);
 app.setApi(async()=>listing);await app.openReuseBase(job);await byId('reuse-base-list').querySelector('input').fire('change');
 app.state.jobs=[{...job,can_use_installed_base:false,phase:'installing'}];let submitted=false;app.setApi(async()=>{submitted=true;return plan;});
 await app.submitReuseBase({preventDefault(){}});assert.equal(submitted,false);assert.match(byId('reuse-base-error').textContent,/任务状态已变化/);

 // Running work first requests cancellation; only the backend stopped flag opens choice.
 const running={...job,phase:'downloading',can_use_installed_base:false,can_cancel:true};app.state.jobs=[running];app.renderJobs();
 assert.match(byId('job-list').textContent,/停止后复用本体/);
 const stopCalls=[];app.setApi(async(path,args)=>{stopCalls.push(path);if(path.endsWith('/cancel'))return{...running,phase:'cancelling',can_cancel:false};if(path==='/api/console/apps')return listing;throw new Error(path);});
 await app.stopBaseForReuse(running);assert.equal(stopCalls.length,1);assert.equal(stopCalls[0],'/api/jobs/base-job/cancel');assert(app.state.reuseBaseAfterStop);
 app.state.jobs=[job];app.maybeOpenStoppedBase();await Promise.resolve();await Promise.resolve();
 assert.equal(stopCalls[1],'/api/console/apps');assert.equal(app.state.reuseBaseAfterStop,null);

 // Late responses from a closed/invalidated picker do not change selection.
 let resolve;app.setApi(async()=>await new Promise(r=>resolve=r));const pending=app.openReuseBase(job);await Promise.resolve();
 app.state.reuseBase=null;app.state.reuseBaseSeq++;byId('reuse-base-list').replaceChildren();resolve(listing);await pending;
 assert.equal(byId('reuse-base-list').querySelectorAll('input').length,0);
 console.log('Existing base UI passed: explicit installed selection, stopped-task guard, cancellation before reuse, late-response guard, real skip labels without download percentages.');
})().catch(error=>{console.error(error);process.exitCode=1;});
