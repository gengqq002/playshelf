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
let source=fs.readFileSync('web/app.js','utf8');source=source.replace('  boot();',`  globalThis.testApp = {state,bindEvents,selectFile,shareSelections,sortedComponentSelections,inferComponentRole,componentSelectionError,prepareInstallPlanRequest,renderFiles,updateSelection,createJob,renderJobs,openPackageChoice,submitPackageChoice,openPasswordRetry,submitPasswordRetry,jobAction,progressData,installationLabel,loadJobs,poll,pollJobs,refreshJobTimes,currentJobWork,renderJobsSync,lockApp,setApi(fn){api=fn;},stubLoads(){loadJobs=async()=>{};showPage=()=>{};}};`);
let now=Date.now(); const scheduled=[]; const context={Date:class extends Date { static now(){return now;} },crypto:require('node:crypto').webcrypto,document,window:{addEventListener(){}},location:{origin:'http://test.invalid',hash:'',pathname:'/',search:''},history:{replaceState(){}},sessionStorage:{setItem(){},getItem(){return null;},removeItem(){}},URL,URLSearchParams,AbortController,setTimeout:(fn,ms)=>{scheduled.push({fn,ms});return scheduled.length;},clearTimeout(){},console};context.globalThis=context;vm.runInNewContext(source,context);
const app=context.testApp;app.state.authenticated=true;app.state.token='test-token';
const byId=id=>ids.get(id);
const fixture=(folder,name,id)=>({fs_id:id,path:`/Example Game/${folder}/${name}`,name,size:1024,supported:true});
const base=fixture('本体','base.pkg','base');
const update=fixture('v1.95补丁','patch.pkg','update');
const dlc=fixture('DLC合集','extra.pkg','dlc');
const secondDlc=fixture('New DLC(新增)','extra-two.pkg','dlc2');
function newShare(){app.state.share={item:{title:'Example Game',share_url:'https://example.invalid/share',share_pwd:'test'},loading:false};byId('share-dialog').showModal();return app.state.share;}
const roles=()=>Array.from(app.sortedComponentSelections(),entry=>entry.role);
(async()=>{
 assert.equal(app.inferComponentRole(base),'base');
 assert.equal(app.inferComponentRole(update),'update');
 assert.equal(app.inferComponentRole(dlc),'dlc');
 assert.equal(app.inferComponentRole(secondDlc),'dlc');
 assert.equal(app.inferComponentRole({path:'/Example Base/Update/extra.pkg'}),'update');
 assert.equal(app.inferComponentRole({path:'/database/v2-update.pkg'}),'update');
 assert.equal(app.inferComponentRole({path:'/database/file.pkg'}),'unknown');
 newShare(); app.selectFile(dlc); app.selectFile(update); app.selectFile(secondDlc); app.selectFile(base);
 assert.deepEqual(roles(),['base','update','dlc','dlc']);
 assert.equal(byId('download-install-button').disabled,false);
 assert.equal(byId('share-selection-list').querySelectorAll('select').length,4);
 app.renderFiles([fixture('其他目录','unrelated.pkg','other')]);
 assert.equal(app.shareSelections().size,4,'folder navigation retains selections');
 assert.match(byId('selected-filesize').textContent,/本体 → 升级补丁 → DLC/);
 const controls=byId('share-selection-list').querySelectorAll('select');controls[2].value='unknown';await controls[2].fire('change');
 assert.equal(byId('download-install-button').disabled,true);assert.equal(byId('download-only-button').disabled,false);
 assert.match(byId('share-selection-note').textContent,/请先确认/);
 const unknownControl=byId('share-selection-list').querySelectorAll('select').find(x=>x.value==='unknown');unknownControl.value='dlc';await unknownControl.fire('change');
 assert.equal(byId('download-install-button').disabled,false);
 app.selectFile(fixture('本体','alternate.pkg','alternate'));
 assert.equal(byId('download-install-button').disabled,true);assert.match(byId('share-selection-note').textContent,/一个游戏本体/);
 app.selectFile(fixture('本体','alternate.pkg','alternate'));
 app.selectFile(fixture('升级补丁','other-update.pkg','other-update'));
 assert.equal(byId('download-install-button').disabled,true);assert.match(byId('share-selection-note').textContent,/一个升级补丁/);
 app.selectFile(fixture('升级补丁','other-update.pkg','other-update'));

 // Plans must be sent atomically and a lost response must reuse the same ID.
 app.stubLoads();const requests=[];
 app.setApi(async(path,args)=>{requests.push({path,body:args.body});throw new Error('response timeout');});
 await app.createJob('download_install');
 assert.equal(requests.length,1);assert.equal(requests[0].path,'/api/install-plans');
 assert.deepEqual(Array.from(requests[0].body.components,c=>c.role),['base','update','dlc','dlc']);
 assert.equal(app.shareSelections().size,4);assert.equal(app.state.share.planAttempt.uncertain,true);
 assert.equal(byId('share-selection-list').querySelectorAll('select').every(x=>x.disabled),true);
 app.selectFile(fixture('DLC','new.pkg','new'));assert.equal(app.shareSelections().size,4);
 await app.createJob('download');assert.equal(requests.length,1,'uncertain plan cannot change modes');
 app.setApi(async(path,args)=>{requests.push({path,body:args.body});return{id:'plan1',components:[]};});
 await app.createJob('download_install');
 assert.equal(requests[0].body.request_id,requests[1].body.request_id);
 assert.equal(app.shareSelections().size,0);assert.equal(byId('share-dialog').open,false);

 // Patch-only and unknown downloads remain valid distinct cases.
 newShare();app.selectFile(update);assert.equal(byId('download-install-button').disabled,false);
 await app.createJob('download_install');assert.equal(requests.at(-1).body.components[0].role,'update');
 newShare();app.selectFile(fixture('未分类','one.pkg','one'));app.selectFile(fixture('未分类','two.pkg','two'));
 await app.createJob('download');assert.equal(requests.at(-1).path,'/api/install-plans');assert.equal(requests.at(-1).body.components[0].role,'unknown');

 // Representative share layout: base / version patch / DLC collection / extra DLC.
 newShare();byId('archive-password').value='synthetic-archive-password';
 for (const [folder,count] of [['本体',3],['v2.00补丁',4],['DLC合集',8],['Extra DLC 新增',1]]) {
   const file=fixture(folder,'part01.rar',folder);file.supported=false;
   const archive={name:`${folder}.rar`,kind:'rar',complete:true,files_count:count,total_bytes:count*1024,first_file:file};
   app.renderFiles([file],[archive]);await byId('share-file-list').querySelector('.archive-row').fire('click');
 }
 assert.equal(app.shareSelections().size,4);assert.deepEqual(roles(),['base','update','dlc','dlc']);
 assert.match(byId('selected-filesize').textContent,/16 KB.*4 组压缩包/);
 await app.createJob('download_install');
 assert.equal(requests.at(-1).body.components.every(x=>x.archive===true&&x.archive_password==='synthetic-archive-password'),true);
 assert.equal(requests.at(-1).body.components.length,4,'one component per archive, not per volume');

 // Grouping retains all independent jobs, sorting and actual blocked status.
 const component=(id,role,order,phase='queued')=>({id,title:'Example Game',plan_id:'plan1',component_role:role,component_order:order,component_label:`${role}.pkg`,filename:`${role}.pkg`,mode:'download_install',phase,download:{bytes:0,total_bytes:1024,percent:0},transfer:{bytes:0,total_bytes:1024,percent:0}});
 const first=component('base','base',0,'completed');first.installation={state:'verified'};
 const second=component('update','update',1);second.dependency_state='blocked';second.blocked_reason='等待本体安装核验';
 const third=component('dlc','dlc',2);third.dependency_state='blocked';third.blocked_reason='等待补丁安装核验';
 app.state.jobs=[third,{id:'independent',title:'Independent',phase:'failed',mode:'download'},second,first];
 app.state.plans=[{id:'plan1',title:'Example Game',mode:'download_install'}];app.renderJobs();
 let list=byId('job-list');assert.equal(list.querySelectorAll('.install-plan').length,1);assert.equal(list.querySelectorAll('.job-card').length,4);
 const group=list.querySelector('.install-plan');assert.match(group.querySelector('.install-plan-summary').textContent,/1 \/ 3 项完成/);
 assert.deepEqual(group.querySelectorAll('.job-header-text').map(x=>x.querySelector('h3').textContent),['base.pkg','update.pkg','dlc.pkg']);
 assert.equal(group.querySelectorAll('.job-current-work').some(x=>x.textContent.includes('等待本体安装核验')),true);
 assert.equal(group.querySelectorAll('.job-phase').filter(x=>x.textContent==='等待前置内容').length,2);
 assert.equal(group.querySelectorAll('.job-card')[1].querySelector('.progress-stage').querySelector('.stage-value').textContent,'0.0%');
 app.state.jobFilter='active';app.renderJobs();assert.equal(byId('job-list').querySelector('.install-plan').querySelectorAll('.job-card').length,2);app.state.jobFilter='all';

 // DLC archives can select many packages; base/update remains single-version.
 const archive={...third,id:'archive',phase:'awaiting_package',archive:{},extraction:{packages:[{id:'p1',name:'one.pkg',size:10},{id:'p2',name:'two.pkg',size:20}]}};
 app.state.jobs=[archive];app.openPackageChoice(archive);
 let inputs=byId('package-choice-list').querySelectorAll('input');assert.equal(inputs.every(x=>x.type==='checkbox'),true);
 await byId('package-choice-list').querySelectorAll('button')[0].fire('click');
 assert.equal(inputs.every(x=>x.checked),true);assert.equal(byId('package-choice-submit').disabled,false);
 let packageRequest;app.setApi(async(path,args)=>{packageRequest={path,body:args.body};return{...archive,phase:'extracting'};});
 await app.submitPackageChoice({preventDefault(){}});assert.equal(packageRequest.path,'/api/jobs/archive/select-packages');assert.deepEqual(Array.from(packageRequest.body.package_ids),['p1','p2']);
 const baseArchive={...archive,component_role:'base'};app.state.jobs=[baseArchive];app.openPackageChoice(baseArchive);
 inputs=byId('package-choice-list').querySelectorAll('input');assert.equal(inputs.every(x=>x.type==='radio'),true);assert.equal(byId('package-choice-list').querySelectorAll('button').length,0);
 inputs[0].checked=true;await inputs[0].fire('change');await app.submitPackageChoice({preventDefault(){}});assert.equal(packageRequest.path,'/api/jobs/archive/select-package');assert.equal(packageRequest.body.package_id,'p1');
 archive.package_bundle=[{id:'p1',name:'one.pkg',state:'completed'},{id:'p2',name:'<unsafe>.pkg',state:'ready',transfer:{bytes:10,total_bytes:20,percent:50}}];archive.bundle_current='p2';archive.phase='installing';
 app.state.jobs=[archive];app.renderJobs();const bundle=byId('job-list').querySelector('.package-bundle');
 assert.match(bundle.textContent,/1 \/ 2 项完成/);assert.match(bundle.textContent,/传输 10 B \/ 20 B · 50.0%/);assert.equal(bundle.querySelectorAll('unsafe').length,0);
 archive.phase='failed';archive.bundle_current='p1';
 archive.package_bundle=[{id:'p1',name:'one.pkg',state:'pending'},{id:'p2',name:'two.pkg',state:'pending'}];
 app.renderJobs();
 const bundleLabels=()=>byId('job-list').querySelectorAll('.package-bundle-state').map(node=>node.textContent);
 assert.deepEqual(bundleLabels(),['任务失败','尚未处理']);
 assert.equal(byId('job-list').querySelector('.package-bundle-state').classList.contains('failed'),true);
 archive.package_bundle[0].state='completed';archive.bundle_current='p2';archive.phase='interrupted';
 app.renderJobs();assert.deepEqual(bundleLabels(),['安装完成','任务已中断']);
 archive.phase='installing';archive.dependency_state='ready';app.renderJobs();
 assert.deepEqual(bundleLabels(),['安装完成','正在安装']);
 console.log('Component plan UI passed: role hints/corrections, cross-directory selection, atomic idempotent plan submission, dependencies, grouped progress, multi-PKG choices and safe text rendering.');
})().catch(error=>{console.error(error);process.exitCode=1;});
