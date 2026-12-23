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
let source=fs.readFileSync('web/app.js','utf8');source=source.replace('  boot();',`  globalThis.testApp = {state,bindEvents,renderFiles,updateSelection,createJob,renderJobs,openPackageChoice,submitPackageChoice,openPasswordRetry,submitPasswordRetry,jobAction,progressData,installationLabel,loadJobs,poll,pollJobs,refreshJobTimes,currentJobWork,renderJobsSync,lockApp,setApi(fn){api=fn;},stubLoads(){loadJobs=async()=>{};showPage=()=>{};}};`);
let now=Date.now(); const scheduled=[]; const context={Date:class extends Date { static now(){return now;} },crypto:require('node:crypto').webcrypto,document,window:{addEventListener(){}},location:{origin:'http://test.invalid',hash:'',pathname:'/',search:''},history:{replaceState(){}},sessionStorage:{setItem(){},getItem(){return null;},removeItem(){}},URL,URLSearchParams,AbortController,setTimeout:(fn,ms)=>{scheduled.push({fn,ms});return scheduled.length;},clearTimeout(){},console};context.globalThis=context;vm.runInNewContext(source,context);
const app=context.testApp;app.state.authenticated=true;app.state.token='test-token';
const byId=id=>ids.get(id);
const verification={state:'hashing',label:'安装前校验 NAS 安装包',operation:'preinstall_package',file_name:'base.pkg',bytes:256,total_bytes:1024,percent:25,started_at:new Date(now-65000).toISOString(),updated_at:new Date(now).toISOString()};
const job={id:'active',title:'active game',phase:'verifying',mode:'download_install',can_cancel:true,archive:{kind:'rar',volumes_count:8,downloaded_volumes:8},download:{bytes:2048,total_bytes:2048,percent:100},extraction:{state:'completed',bytes:1024,total_bytes:1024,percent:100},transfer:{bytes:0,total_bytes:1024,percent:0},verification};
function render(){app.state.jobs=[job];app.renderJobs();return byId('job-list');}
(async()=>{
 let list=render();let card=list.querySelector('.job-verification');
 assert.equal(list.querySelectorAll('.job-progress')[0].querySelectorAll('.progress-stage').length,4);
 assert.match(list.querySelector('.job-current-work').textContent,/安装前校验 NAS 安装包/);
 assert.equal(card.querySelector('.stage-value').textContent,'25.0%');assert.match(card.querySelector('.stage-detail').textContent,/256 B \/ 1 KB/);
 assert.match(card.querySelector('.job-verification-times').textContent,/1分 5秒.*读取记录更新/);
 assert.equal(card.querySelector('.progress-stage').classList.contains('done'),false);
 verification.bytes=1024;verification.percent=100;list=render();card=list.querySelector('.job-verification');
 assert.match(card.querySelector('.stage-detail').textContent,/读取完成，正在确认校验结果/);
 assert.equal(card.querySelector('.progress-stage').classList.contains('done'),false);
 verification.state='completed';job.phase='failed';job.error='expected hash mismatch';list=render();card=list.querySelector('.job-verification');
 assert.match(card.querySelector('.job-verification-heading').textContent,/读取完成，任务失败/);
 assert.equal(card.querySelector('.progress-stage').classList.contains('done'),false);assert.doesNotMatch(card.querySelector('.job-verification-heading').textContent,/校验通过|校验完成/);
 assert.match(card.querySelector('.job-verification-note').textContent,/是否校验通过以任务结果为准/);
 verification.state='failed';list=render();assert.match(list.querySelector('.job-verification-heading').textContent,/校验失败/);
 job.phase='verifying';delete job.error;verification.state='hashing';verification.percent=50;verification.bytes=512;
 app.state.jobs=[{id:'newer',title:'new',phase:'queued'},{id:'older',title:'old',phase:'queued'},job];app.renderJobs();
 const hints=byId('job-list').querySelectorAll('.job-current-work').map(x=>x.textContent);
 assert.match(hints[0],/排队第 2 项.*active game/);assert.match(hints[1],/排队第 1 项.*active game/);
 const prior=job.verification;delete job.verification;list=render();assert.equal(list.querySelector('.job-verification'),null);assert.match(list.querySelector('.job-current-work').textContent,/等待后台返回实际进度/);job.verification=prior;
 verification.file_name='<img src=x onerror=alert(1)>';list=render();assert.equal(list.querySelector('.job-verification-file').textContent,verification.file_name);assert.equal(list.querySelectorAll('img').length,0);verification.file_name='base.pkg';

 // Complete-file verification must not use the historical PFS-only label.
 verification.operation='package_integrity';verification.progress_scope='whole_file';
 verification.percent=50;verification.bytes=512;list=render();card=list.querySelector('.job-verification');
 assert.match(card.querySelector('.stage-title').textContent,/安装包完整校验/);
 assert.match(card.querySelector('.job-verification-note').textContent,/完整安装包.*同次读取/);
 verification.percent=100;verification.bytes=1023;list=render();card=list.querySelector('.job-verification');
 assert.equal(card.querySelector('.stage-value').textContent,'99.9%');
 verification.bytes=1024;list=render();card=list.querySelector('.job-verification');
 assert.match(card.querySelector('.stage-detail').textContent,/读取完成，正在确认校验结果/);
 assert.doesNotMatch(card.querySelector('.stage-detail').textContent,/镜像数据块已读完/);
 assert.equal(card.querySelector('.progress-stage').classList.contains('done'),false);
 // Old jobs still describe their old PFS progress accurately.
 delete verification.progress_scope;list=render();card=list.querySelector('.job-verification');
 assert.match(card.querySelector('.stage-title').textContent,/PFS 镜像数据块/);
 assert.match(card.querySelector('.stage-detail').textContent,/镜像数据块已读完/);
 verification.operation='preinstall_package';verification.percent=50;verification.bytes=512;

 app.setApi(async(path)=>{assert.equal(path,'/api/jobs');return {items:[job]};});
 app.state.jobsSignature='';await app.loadJobs();const stable=byId('job-list').querySelector('.job-verification');
 now+=120000;await app.loadJobs();assert.equal(byId('job-list').querySelector('.job-verification'),stable);
 assert.match(stable.querySelector('.job-verification-times').textContent,/3分 5秒/);
 assert.match(byId('jobs-live-status').textContent,/任务已同步/);assert.equal(byId('jobs-sync-error').hidden,true);
 const retained=app.state.jobs;
 app.setApi(async()=>{throw new Error('temporary network failure');});
 await assert.rejects(app.loadJobs());assert.equal(app.state.jobs,retained);assert.equal(byId('job-list').querySelector('.job-verification'),stable);
 assert.match(byId('jobs-live-status').textContent,/同步中断/);assert.match(byId('jobs-sync-error').textContent,/保留上次任务数据.*自动重试/);
 app.setApi(async()=>({items:[job]}));await app.loadJobs();assert.equal(byId('jobs-sync-error').hidden,true);
 app.setApi(async()=>({unexpected:true}));await assert.rejects(app.loadJobs());assert.equal(app.state.jobs.length,1);

 let resolveStatus;let jobsCalls=0;
 app.state.sourcesLoaded=true;app.state.sourcePollTick=0;
 app.setApi(async(path)=>{if(path==='/api/status')return await new Promise(r=>resolveStatus=r);if(path==='/api/jobs'){jobsCalls++;return {items:[job]};}throw new Error('unexpected '+path);});
 const statusPending=app.poll();await Promise.resolve();
 await app.pollJobs();await app.pollJobs();assert.equal(jobsCalls,2);assert.equal(app.state.polling,true);
 assert(scheduled.some(x=>x.fn===app.pollJobs&&x.ms===2000));
 resolveStatus({});await statusPending;

 let resolveSource;app.state.sourcesLoaded=false;
 app.setApi(async(path)=>{if(path==='/api/status')return {};if(path==='/api/sources')return await new Promise(r=>resolveSource=r);if(path==='/api/jobs'){jobsCalls++;return {items:[job]};}throw new Error('unexpected '+path);});
 const sourcePending=app.poll();for(let n=0;n<12&&!resolveSource;n++)await Promise.resolve();assert(resolveSource);
 const before=jobsCalls;await app.pollJobs();await app.pollJobs();assert.equal(jobsCalls,before+2);assert.equal(app.state.polling,true);
 resolveSource({items:[]});await sourcePending;

 let resolveJobs;let calls=0;
 app.setApi(async()=>{calls++;return await new Promise(r=>resolveJobs=r);});
 const first=app.pollJobs();await Promise.resolve();const second=app.pollJobs();const manual=app.loadJobs();await Promise.resolve();assert.equal(calls,1);
 resolveJobs({items:[job]});await Promise.all([first,second,manual]);assert.equal(app.state.jobsRequest,null);

 app.setApi(async()=>await new Promise(r=>resolveJobs=r));const logoutPending=app.pollJobs();await Promise.resolve();
 app.state.authenticated=false;const timerCount=scheduled.length;const previous=app.state.jobs;
 resolveJobs({items:[]});await logoutPending;
 assert.equal(app.state.jobs,previous);assert.equal(scheduled.length,timerCount);
 await app.pollJobs();assert.equal(scheduled.length,timerCount);
 app.state.authenticated=true;app.state.token='same-token';
 let resolveOld,resolveNew;let sessionCalls=0;
 app.setApi(async()=>{sessionCalls++;return await new Promise(r=>{if(sessionCalls===1)resolveOld=r;else resolveNew=r;});});
 const oldSession=app.pollJobs();await Promise.resolve();const oldGeneration=app.state.sessionSeq;
 app.lockApp();assert(app.state.sessionSeq>oldGeneration);assert.equal(app.state.jobsRequest,null);
 app.state.authenticated=true;app.state.token='same-token';app.state.sessionSeq+=1;
 const newSession=app.pollJobs();await Promise.resolve();assert.equal(sessionCalls,2);const currentRequest=app.state.jobsRequest;
 resolveOld({items:[{id:'old-session',phase:'failed'}]});await oldSession;
 assert.equal(app.state.jobsRequest,currentRequest);assert.equal(app.state.jobsPolling,true);assert.notEqual(app.state.jobs[0]?.id,'old-session');
 resolveNew({items:[{...job,id:'new-session'}]});await newSession;assert.equal(app.state.jobs[0].id,'new-session');assert.equal(app.state.jobsPolling,false);
 console.log('verification UI checks passed: real byte hash progress, read100 not verified success, stage history, elapsed unchanged payload refresh, queue blocker, sync errors retain data, independent slow status/source polling, single flight, logout and same-token new session');
})().catch(error=>{console.error(error);process.exitCode=1;});
