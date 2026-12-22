// Real Chromium; every HTTP request is intercepted by in-memory fixtures.
// HGE_PLAYWRIGHT_PATH=/path/to/playwright-core HGE_CHROME_PATH=/path/to/chrome node test_ux_browser.cjs
const {chromium}=require(process.env.HGE_PLAYWRIGHT_PATH || 'playwright-core')
const fs=require('node:fs'), path=require('node:path'), assert=require('node:assert/strict')
const root=__dirname, dir=process.env.HGE_BROWSER_SOURCE || root
const shots=process.env.HGE_BROWSER_OUTPUT || fs.mkdtempSync(path.join(require('node:os').tmpdir(),'hge-ux-browser-')); fs.mkdirSync(shots,{recursive:true})
const sleep=ms=>new Promise(r=>setTimeout(r,ms))
const now=Date.now()
const accounts=[{id:'demo-a',provider:'codex',label:'Sample A',note:'演示账号 A',enabled:true,health:'ok',kind:'oauth',refresh_supported:true},{id:'demo-b',provider:'claude',label:'Sample B',note:'演示账号 B',enabled:true,health:'limited',kind:'oauth',refresh_supported:true,cooldown_count:1,cooldowns:[{scope:'credential',reason:'quota',retry_at:now+900000}]},{id:'demo-c',provider:'codex',label:'Sample C',enabled:false,health:'ok',kind:'oauth'}]
const state={observed_at:now,accounts,quotas:[],settings:{},routing:{strategy:'fill-first',request_retry:3},errors:[],client_keys:[],unified_quotas:{sources:{},cards:[],entities:[]},model_governance:{channels:[]}}
const window1={window_id:'q1',window:'five_hour',scope:'shared_pool',data_quality:'measured',sampled_at_ms:now-60000,usage:{remaining_percent:42},reset:{next_reset_at_ms:now+3600000*4},forecast:{status:'estimate',exhausts_before_reset:true,hours_until_exhausted:2}}
const window2={window_id:'q2',window:'weekly',scope:'shared_pool',data_quality:'stale',stale:true,sampled_at_ms:now-7200000,usage:{remaining_percent:84},reset:{next_reset_at_ms:now+3600000*24},forecast:{status:'estimate',exhausts_before_reset:true,hours_until_exhausted:3}}
state.quotas=[{id:'q1',account_id:'demo-a',window:'five_hour',remaining:42,valid:true,observed_at:now-60000,reset_at:now+3600000*4},{id:'q2',account_id:'demo-a',window:'weekly',remaining:84,valid:true,stale:true,observed_at:now-7200000,reset_at:now+3600000*24}]
state.quota_report={entries:[{entry_id:'demo-a',data_quality:'measured',windows:[window1,window2]}]}
state.client_keys=[{id:'demo-key',alias:'演示密钥',masked_key:'sk-…fake'}]
state.codex_quality={accounts:{'demo-a':{status:'healthy',guard:{enabled:true},badge:'测试数据',fp_status:'untested',routing_status:'unknown'}}}
const event=(label,failed=false)=>({ts_ms:now,agent:label,purpose:'演示请求',device:'Studio',provider:'codex',account:'Sample A',model:'gpt-example',resolved_model:'gpt-example',channel:'gateway',input_total:16000,output:200,cache_hit_rate:82.5,duration_ms:1920,ttft_ms:300,tok_per_sec:100,cost_usd:0.005,failed,status_code:failed?429:200})
const requests=[], pending=[], posts=[]
let holdState=false, customStream=null, customUsage=null, failState=false, failStream=false, failUsage=false, holdStream=false, holdUsage=false, failQuota=false, failHealth=false, holdLogs=false, failLogs=false, failYaml=false
const usage=(q)=>({window:q.get('window'),scope:q.get('scope'),provider:q.get('provider')||'',generated_at:now,summary:{tokens:q.get('window')==='today'?1024:777777,input:1024,output:200,requests:2,failed:0,estimated_usd:0.5,priced_requests:2},agents:[{id:'local',label:'演示工具',source:'local',tokens:500,requests:2}],providers:[{id:'codex',label:'Codex',tokens:500,requests:2}],accounts:[],models:[],registered_devices:[],devices:[]})
const fileMap={'/':'index.html','/app.js':'app.js','/style.css':'style.css','/api/assets/pool.js':'pool.js','/api/assets/pool.css':'pool.css','/api/vendor/charts.js':'vendor/charts.js','/api/vendor/echarts.min.js':'vendor/echarts.min.js'}
;(async()=>{
 const browser=await chromium.launch({executablePath:process.env.HGE_CHROME_PATH || '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',headless:true,args:['--disable-background-networking','--no-first-run','--disable-sync']})
 const page=await browser.newPage({viewport:{width:1440,height:920},colorScheme:'light',serviceWorkers:'block'})
 page.setDefaultTimeout(3000); const errors=[];page.on('pageerror',e=>errors.push(String(e)))
 await page.route('**/*',async route=>{
 const req=route.request(),url=new URL(req.url()),p=url.pathname,q=url.searchParams
 if(url.origin!=='http://hg.test')return route.abort()
 if(fileMap[p]){let f=path.join(dir,fileMap[p]);if(!fs.existsSync(f)) f=path.join(root,fileMap[p]);return route.fulfill({path:f,contentType:f.endsWith('.js')?'application/javascript':f.endsWith('.css')?'text/css':'text/html'})}
 if(!p.startsWith('/api/'))return route.fulfill({status:404,body:'not found'})
 const send=(data,status=200)=>route.fulfill({status,json:data})
 requests.push(p+url.search)
 if(req.method()==='POST'){posts.push({path:p,body:req.postDataJSON()});if(p==='/api/quota/refresh')return send(failQuota?{error:'额度接口暂不可用'}:{ok:true},failQuota?503:200);return send({ok:true})}
 if(p==='/api/state'){if(holdState){pending.push({type:'state',q:'',release:()=>send(state)});return}return failState?send({error:'offline'},503):send(state)}
 if(p==='/api/unified-stream'){if(customStream)return send(customStream(q));const payload={events:[event(q.get('q')||q.get('filter')||'all',q.get('filter')==='failed')],pulse:{sample_size:1,success_rate:q.get('filter')==='failed'?0:100,failed:q.get('filter')==='failed'?1:0,slow:0,low_cache:0,low_speed:0},total:1,devices:[{id:'studio',label:'Studio'}],has_more:false};if(holdStream){pending.push({type:'stream',q:q.toString(),release:()=>send(payload)});return}return failStream?send({error:'测试：监测读取失败'},503):send(payload)}
 if(p==='/api/unified-usage'){const payload=customUsage?customUsage(q):usage(q);if(holdUsage){pending.push({type:'usage',q:q.toString(),release:()=>send(payload)});return}return failUsage?send({error:'测试：统计读取失败'},503):send(payload)}
 if(p==='/api/slots')return send({slots:[
 {id:'slot/demo-text',system:'演示系统',label:'对话模型',kind:'chat',model:'example-long-model-name-with-fallback',model_available:false,health:'error',health_reason:'主模型暂不可用（演示）',enabled:true,fallbacks:['example-backup'],revision:'fake',stats:{requests_24h:5,failed_24h:2}},
 {id:'slot/demo-ok',system:'演示系统',label:'摘要模型',kind:'chat',model:'example-backup',model_available:true,health:'ok',enabled:true,revision:'fake',stats:{requests_24h:10,last_ok_at:now,last_at:now}}
 ],summary:{total:2,error:1,warn:0,ok:1,requests_24h:15,failed_24h:2},generated_at:now,available_models:[{id:'example-backup',kind:'chat'},{id:'example-long-model-name-with-fallback',kind:'chat'}]})
 if(p==='/api/model-impact')return send({models:[],generated_at:now})
 if(p==='/api/insights')return send(q.get('kind')?{events:[],total:0}:{summary:{},days:1,generated_at:now,accounts:[],models:[],apps:[]})
 if(p==='/api/health')return failHealth?send({error:'测试：维护状态不可用'},503):send({core_update:{state:'up_to_date'},plugins:{plugins:[]},db_bytes:1024,wal_bytes:2048})
 if(p==='/api/config/yaml')return failYaml?send({error:'测试：配置读取失败'},503):send({yaml:'server:\n  port: 8000\n',etag:'fake-revision'})
 if(p==='/api/logs'){if(failLogs)return send({error:'测试：日志读取失败'},503);if(q.get('kind')==='main')return send({lines:['synthetic INFO ready']});if(q.get('kind')==='errors')return send({files:[{name:'A.log'},{name:'B.log'}]});const name=q.get('name');const payload={name,content:'synthetic '+name};if(holdLogs){pending.push({type:'logs',q:name,release:()=>send(payload)});return}return send(payload)}

 return send({})
 })
 const go=async id=>{await page.locator('[data-view="'+id+'"]').click();await sleep(330)}
 const snap=async name=>{await page.screenshot({path:path.join(shots,name+'.png'),fullPage:false,animations:'disabled'});return await page.evaluate(()=>({width:innerWidth,doc:document.documentElement.scrollWidth,navWidth:document.querySelector('.topnav').clientWidth,navContent:document.querySelector('.topnav').scrollWidth,heading:document.querySelector('h1')?.textContent}))}
 const checked=[]
 await page.goto('http://hg.test/');await page.locator('h1').waitFor();await sleep(500)
 checked.push(['overview-desktop',await snap('01-overview-desktop')])
 for(const id of ['slots','stream','usage-consumers','usage-providers','accounts','system']){await go(id);checked.push([id,await snap('desktop-'+id)])}
 await page.setViewportSize({width:390,height:844});await go('overview');checked.push(['overview-mobile',await snap('02-overview-mobile')]);await go('stream');checked.push(['stream-mobile',await snap('03-stream-mobile')])
 await page.setViewportSize({width:1440,height:920})
 const results=[]
 const check=async(name,fn)=>{try{await fn();results.push({name,ok:true});console.log('PASS',name)}catch(e){results.push({name,ok:false,reason:String(e)});console.log('FAIL',name,String(e))}}
 const wait=async(fn,msg)=>{for(let i=0;i<100;i++){const r=fn();if(r)return r;await sleep(25)}throw Error(msg)}
 const reset=async()=>{holdUsage=holdStream=holdLogs=failYaml=failQuota=failUsage=failStream=failState=failHealth=failLogs=false;for(const item of pending.splice(0)){try{await item.release()}catch{}}await page.goto('http://hg.test/');await page.locator('h1').waitFor();await sleep(250)}
 const selected=process.env.HGE_CASE
 const run=async(name,fn)=>{if(!selected||selected===name)await check(name,fn)}
 await run('mobile navigation and complete readable request row',async()=>{
   await reset();await page.setViewportSize({width:390,height:844});await go('stream');
   const geo=await page.evaluate(()=>({nav:document.querySelector('.topnav').getBoundingClientRect().width,scroll:document.querySelector('.topnav').scrollWidth,body:document.documentElement.scrollWidth,viewport:innerWidth,status:document.querySelector('.stream-table tbody tr td:last-child').getBoundingClientRect().right}))
   assert.equal(geo.nav,geo.scroll);assert.equal(geo.body,geo.viewport);assert.ok(geo.status<=geo.viewport)
   await page.locator('[data-sfilter=failed]').click();await sleep(250);assert.match(await page.locator('.stream-table tbody').innerText(),/失败 429/)
   await page.locator('.stream-table tbody button').first().click();assert.match(await page.locator('#drawer-body').innerText(),/HTTP 429/);await page.locator('#drawer .close').click();await snap('mobile-failure-visible')
   await page.locator('#reset-stream').click();await sleep(250);assert.match(await page.locator('.stream-table tbody').innerText(),/成功/)
   for(const width of [320,390,768]){await page.setViewportSize({width,height:844});for(const id of ['overview','slots','stream','usage-consumers','usage-providers','accounts','system']){await go(id);assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),width,id+' width '+width)}}
   await page.setViewportSize({width:1440,height:920})
 })
 await run('latest stream search and no overview filter leak',async()=>{
  await reset();await page.setViewportSize({width:1440,height:920});await go('stream')
  holdStream=true;await page.locator('#stream-search').fill('alpha');const alpha=await wait(()=>pending.find(x=>x.type==='stream'&&x.q.includes('q=alpha')),'alpha request missing')
  await page.locator('#stream-search').fill('beta');const beta=await wait(()=>pending.find(x=>x.type==='stream'&&x.q.includes('q=beta')),'latest request missing')
  holdStream=false;await beta.release();await sleep(150);await alpha.release();await sleep(150)
  assert.match(await page.locator('.stream-table tbody').innerText(),/beta/);assert.doesNotMatch(await page.locator('.stream-table tbody').innerText(),/alpha/);
  await go('overview');assert.doesNotMatch(await page.locator('.stream-table tbody').innerText(),/beta/);assert.match(await page.locator('.stream-table tbody').innerText(),/all/)
 })
 await run('stream failure keeps old data labeled; empty is not 100 percent',async()=>{
  await reset();await go('stream');failStream=true;await page.locator('#refresh-stream').click();await sleep(200);assert.match(await page.locator('#view').innerText(),/测试：监测读取失败.*显示上次结果/);await snap('stream-stale')
  await page.locator('#stream-search').fill('unavailable');await sleep(350);assert.match(await page.locator('#view').innerText(),/尚无结果/);assert.doesNotMatch(await page.locator('.pulse-bar').innerText(),/成功率 100%/)
  failStream=false;await page.locator('#retry-stream').click();await sleep(250);assert.match(await page.locator('.stream-table tbody').innerText(),/unavailable/)
 })
 await run('latest usage period survives out of order and errors',async()=>{
  await reset();await go('usage-consumers');holdUsage=true;await page.locator('[data-uwin=today]').click();const early=await wait(()=>pending.find(x=>x.type==='usage'&&x.q.includes('window=today')),'early request missing')
  await page.locator('[data-uwin="30d"]').click();const late=await wait(()=>pending.find(x=>x.type==='usage'&&x.q.includes('window=30d')),'late request missing')
  holdUsage=false;await late.release();await sleep(100);await early.release();await sleep(200);assert.match(await page.locator('[data-uwin="30d"]').getAttribute('class'),/active/);assert.match(await page.locator('.kpi-val').first().innerText(),/77|78/)
  failUsage=true;await page.locator('#refresh').click();await sleep(350);assert.match(await page.locator('#view').innerText(),/测试：统计读取失败.*显示上次结果/)
  failUsage=false;await page.locator('#retry-insights').click();await sleep(250);assert.doesNotMatch(await page.locator('#view').innerText(),/测试：统计读取失败/)
 })
 await run('mobile maintenance and key actions accessible',async()=>{
  await reset();await page.setViewportSize({width:390,height:844});await go('accounts');await page.locator('[data-acctab=keys]').click();await sleep(150);assert.equal(await page.locator('[data-alias="demo-key"]').isVisible(),true);assert.equal(await page.locator('[data-revoke-client-key="demo-key"]').isVisible(),true);await snap('mobile-keys')
  await go('system');await page.locator('[data-systab=maint]').click();await sleep(250);for(const id of ['check-core-update','sync-prices','start-backup','start-slim','auto-refresh'])assert.ok(await page.locator('#'+id).isVisible(),id);await snap('mobile-maintenance');await page.setViewportSize({width:1440,height:920})
 })
 await run('stale quota and failed query truthfulness',async()=>{
  await reset();await go('accounts');
  const row=page.locator('.acc-row').filter({has:page.locator('[data-account="demo-a"]')})
  assert.match(await row.innerText(),/42%/);assert.doesNotMatch(await row.innerText(),/耗尽/);assert.match(await row.innerText(),/已过期/);assert.doesNotMatch(await row.innerText(),/84%/)
  await row.locator('[data-account="demo-a"]').click();assert.match(await page.locator('#drawer-body').innerText(),/上次 84%/);await snap('account-quota-detail');await page.locator('#drawer .close').click()
  failQuota=true;const before=posts.filter(p=>p.path==='/api/quota/refresh').length;await page.locator('#query-quotas').click();await sleep(400);assert.match(await page.locator('#view').innerText(),/成功 0 \/ 2，失败 2/);assert.equal(posts.filter(p=>p.path==='/api/quota/refresh').length-before,2);await page.locator('#quota-failures summary').click();assert.match(await page.locator('#quota-failures').innerText(),/演示账号 A.*额度接口暂不可用/s);await snap('account-refresh-failed')
 })
 await run('initial and refresh failure display recoverable status',async()=>{
  await reset();failState=true;await page.locator('#refresh').click();await sleep(150);assert.match(await page.locator('#notice').innerText(),/上次结果.*未更新/);await snap('state-stale');failState=false;await page.locator('[data-retry-state]').click();await sleep(200);assert.doesNotMatch(await page.locator('#notice').innerText(),/连接中断/)
  failState=true;await page.goto('http://hg.test/');await sleep(200);assert.match(await page.locator('#notice').innerText(),/未取得网关状态/);failState=false;await page.locator('[data-retry-state]').click();await page.locator('h1').waitFor()
 })
 await run('YAML draft survives refresh and cancellation',async()=>{
  await reset();await go('system');await page.locator('[data-systab=maint]').click();await sleep(200);await page.locator('#yaml-panel summary').click();await page.locator('#load-yaml').click();await page.locator('#yaml-editor').fill('server:\n  port: 9999\n');await page.locator('#refresh').click();await sleep(250);assert.ok(await page.locator('#yaml-editor').isVisible());assert.match(await page.locator('#yaml-editor').inputValue(),/9999/)
  const reads=requests.filter(x=>x==='/api/config/yaml').length;await page.locator('#load-yaml').click();await page.locator('#confirm-dialog[open]').waitFor();await page.locator('#confirm-cancel').click();assert.match(await page.locator('#yaml-editor').inputValue(),/9999/);assert.equal(requests.filter(x=>x==='/api/config/yaml').length,reads)
  await page.locator('#load-yaml').click();await page.locator('#confirm-ok').click();await sleep(200);assert.match(await page.locator('#yaml-editor').inputValue(),/8000/);assert.equal(posts.filter(p=>p.path==='/api/config/yaml').length,0)
 })
 await run('real probe actions ask first and cancel sends nothing',async()=>{
  await reset();await go('accounts');await page.locator('[data-account="demo-a"]').click();const before=posts.length;
  for(const mode of ['fingerprint','light','iq']){await page.locator('[data-probe-mode="'+mode+'"]').click();await page.locator('#confirm-dialog[open]').waitFor();assert.match(await page.locator('#confirm-desc').innerText(),/额度|token/i);await page.locator('#confirm-cancel').click();await sleep(100)}
  assert.equal(posts.length,before);await page.locator('#drawer .close').click()
 })
 await run('logs latest file wins and errors stay visible',async()=>{
  await reset();await go('system');await page.locator('[data-systab=logs]').click();await sleep(160);await page.locator('[data-logs-kind=errors]').click();await sleep(160);holdLogs=true
  await page.locator('[data-error-file="A.log"]').click();const a=await wait(()=>pending.find(x=>x.type==='logs'&&x.q==='A.log'),'A missing')
  await page.locator('[data-error-file="B.log"]').click();const b=await wait(()=>pending.find(x=>x.type==='logs'&&x.q==='B.log'),'B missing')
  holdLogs=false;await b.release();await sleep(150);await a.release();await sleep(150);assert.match(await page.locator('.error-split h3').innerText(),/B.log/)
  failLogs=true;await page.locator('#refresh-logs').click();await sleep(250);assert.match(await page.locator('#view').innerText(),/测试：日志读取失败/);failLogs=false
 })
 await run('paused stream ignores automatic dashboard poll',async()=>{
  await reset();await go('stream');await page.locator('#toggle-stream-live').click();const old=requests.filter(x=>x.startsWith('/api/unified-stream?')).length;
  await page.evaluate(()=>load(true,true));await sleep(250);assert.equal(requests.filter(x=>x.startsWith('/api/unified-stream?')).length,old)
  await page.locator('#refresh-stream').click();await sleep(200);assert.equal(requests.filter(x=>x.startsWith('/api/unified-stream?')).length,old+1)
 })
 await run('keyboard drills and dark theme',async()=>{
  await reset();await go('usage-consumers');await page.locator('.drill-button').first().focus();await page.keyboard.press('Enter');await sleep(200);assert.match(await page.locator('.crumbs').innerText(),/全部消耗.*编程与本地工具/s)
  await page.emulateMedia({colorScheme:'dark'});await snap('dark-usage');await page.emulateMedia({colorScheme:'light',serviceWorkers:'block'})
 })
 await run('overview estimates exclude stale unknown and recover together',async()=>{
  await reset();
  state.accounts.push({id:'demo-d',provider:'claude',label:'Unknown',enabled:true,kind:'oauth',health:'ok',refresh_supported:false});
  state.quotas.push({id:'q3',account_id:'demo-b',window:'weekly',remaining:50,valid:true,stale:false,observed_at:Date.now()-1000,reset_at:Date.now()+900000});
  state.quota_capacity={accounts:{
    'demo-a':{windows:{five_hour:{full_usd:300,remaining_usd:999},weekly:{full_usd:100,remaining_pct:84,remaining_usd:84}}},
    'demo-b':{windows:{weekly:{full_usd:200,remaining_pct:50}}},
    'demo-d':{windows:{weekly:{full_usd:400,remaining_pct:80}}}
  }};
  await page.setViewportSize({width:390,height:844});
  await page.locator('#refresh').click();await sleep(400);
  const title=page.locator('.qv-lead'), rows=page.locator('.qv-row');
  assert.match(await title.innerText(),/API 等值估算 \$100/);
  assert.match(await page.locator('.qv-note').innerText(),/1 \/ 3 个启用订阅账号纳入.*非现金余额/);
  let a=rows.filter({has:page.locator('[data-account="demo-a"]')});
  let d=rows.filter({has:page.locator('[data-account="demo-d"]')});
  assert.match(await a.locator('.qv-cell').nth(1).innerText(),/读数已过期/);
  assert.match(await d.locator('.qv-cell').nth(1).innerText(),/剩余额度未知/);
  assert.equal(await d.locator('.qv-cell').nth(1).locator('.meter-fill').count(),0);
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth),390);
  assert.match(await rows.first().innerText(),/演示账号 B/);
  assert.ok(await page.locator('#nav-slots-badge').evaluate(e=>e.getBoundingClientRect().height<18));
  await snap('home-estimate-mixed');
  await a.locator('[data-account="demo-a"]').click();
  const wins=page.locator('#drawer .quota-win-item');
  assert.match(await wins.nth(0).innerText(),/剩余 API 等值 ≈ \$126/);
  assert.doesNotMatch(await wins.nth(0).innerText(),/\$999/);
  assert.doesNotMatch(await wins.nth(1).innerText(),/剩余 API 等值/);
  await page.locator('#drawer .close').click();
  await go('accounts');
  const row=page.locator('.acc-row').filter({has:page.locator('[data-account="demo-a"]')});
  assert.match(await row.innerText(),/剩 \$126/);assert.doesNotMatch(await row.innerText(),/\$999/);
  await go('overview');
  // A new current read replaces the expired weekly value; total and row change together.
  Object.assign(state.quotas[1],{stale:false,remaining:25,observed_at:Date.now()-1000});
  Object.assign(window2,{stale:false,data_quality:'measured',sampled_at_ms:Date.now()-1000,usage:{remaining_percent:25}});
  await page.locator('#refresh').click();await sleep(400);
  assert.match(await title.innerText(),/API 等值估算 \$125/);
  assert.match(await page.locator('.qv-note').innerText(),/2 \/ 3 个/);
  assert.match(await a.locator('.qv-cell').nth(1).innerText(),/\$25/);
  failState=true;await page.locator('#refresh').click();await sleep(250);
  assert.match(await title.innerText(),/暂无当前估算/);
  assert.match(await page.locator('.qv-note').innerText(),/0 \/ 3 个/);
  failState=false;await page.locator('[data-retry-state]').click();await sleep(350);
  assert.match(await title.innerText(),/\$125/);
  await page.setViewportSize({width:1440,height:920});
 })
 await run('matrix totals coverage and unavailable cost are truthful',async()=>{
  await reset();
  customUsage=q=>{
    const all=Array.from({length:30},(_,i)=>({agent_id:'agent:'+i,agent_label:'Demo '+i,provider_id:'chatgpt',provider_label:'ChatGPT',tokens:1000+i,requests:1,cost_usd:0}));
    const old=all.slice().reverse().slice(0,24);
    return {window:q.get('window'),scope:q.get('scope'),provider:q.get('provider')||'',generated_at:now,summary:{tokens:30435,input:30435,output:0,requests:30,failed:0,priced_requests:0},agents:all.map(f=>({id:f.agent_id,label:f.agent_label,source:'local',tokens:f.tokens,requests:1})),providers:[{id:'chatgpt',label:'ChatGPT',tokens:30435,requests:30,share:100}],accounts:[{id:'demo',label:'Demo',tokens:30435,requests:30}],models:[],registered_devices:[],devices:[],flows:old,matrix_flows:all,matrix_coverage:{complete:true,shown_edges:30,total_edges:30,shown_tokens:30435,total_tokens:30435,shown_requests:30,total_requests:30}};
  };
  await go('usage-consumers');await page.locator('#refresh').click();await sleep(250);await page.locator('[data-cmetric="requests"]').first().click();
  assert.equal(await page.locator('.mx-sum').evaluateAll(ns=>ns.reduce((n,e)=>n+Number(e.firstChild.textContent),0)),30);
  await snap('matrix-30-of-30');
  // Older server can only offer top-24 relations: remaining must visibly be excluded, never understated as total.
  const full=customUsage;customUsage=q=>{const r=full(q);delete r.matrix_flows;delete r.matrix_coverage;return r};
  await page.locator('#refresh').click();await sleep(250);assert.match(await page.locator('.mx-note').innerText(),/矩阵覆盖不完整.*24.*30/);
  await page.locator('[data-cmetric=cost]').first().click();
  assert.match(await page.locator('.stage').filter({has:page.locator('.mx-note')}).innerText(),/有调用记录，但费用尚未计价/);assert.doesNotMatch(await page.locator('.stage').filter({has:page.locator('.mx-note')}).innerText(),/还没有用量/);
  customUsage=full;await go('usage-providers');await page.locator('#refresh').click();await sleep(250);await page.locator('[data-cmetric=requests]').first().click();
  await page.locator('.mx-name[data-pdrill-id]').first().click();await sleep(350);assert.ok(await page.locator('#ec-provider-hier').isVisible());assert.ok(await page.locator('[data-pmode=matrix]').evaluate(e=>e.disabled && !e.classList.contains('active')));assert.match(await page.locator('[data-pmode=treemap]').getAttribute('class'),/active/);
  await page.locator('[data-pdrill-reset]').click();await sleep(250);assert.ok(await page.locator('.mx').isVisible());assert.match(await page.locator('[data-pmode=matrix]').getAttribute('class'),/active/);
  await go('usage-consumers');await page.locator('[data-cdrill-cat="coding"].drill-button').click();await sleep(150);assert.ok(await page.locator('#ec-consumer-hier').isVisible());assert.ok(await page.locator('[data-cmode=matrix]').evaluate(e=>e.disabled&&!e.classList.contains('active')));assert.match(await page.locator('[data-cmode=treemap]').getAttribute('class'),/active/);
  customUsage=null;
 })
 await run('stream coverage offers older cursor and resets on filters',async()=>{
  await reset();customStream=q=>{
    const before=q.get('before'), failed=q.get('filter')==='failed';
    return {events:before?[event('older',failed)]:[],pulse:{sample_size:10,failed:0,success_rate:100},total:before?1:0,devices:[],has_more:false,
      coverage:{truncated:!before,counts_are_partial:!before,scan_limit_per_source:300,next_before:before?null:'opaque-older-token',unread_sources:[]}};
  }
  await go('stream');await page.locator('[data-sfilter=failed]').click();await sleep(250);
  assert.match(await page.locator('#view').innerText(),/片段暂无匹配记录|片段没有匹配记录/);assert.match(await page.locator('#view').innerText(),/不是完整历史总数/);assert.ok(await page.locator('#stream-older').isEnabled());
  await page.locator('#stream-older').click();await sleep(220);assert.match(await page.locator('.stream-table tbody').innerText(),/older/);assert.ok(await page.locator('#stream-head').isEnabled());
  assert.ok(requests.some(x=>x.includes('before=opaque-older-token')));
  const count=requests.filter(x=>x.startsWith('/api/unified-stream?')).length;
  await page.evaluate(()=>load(true,true));await sleep(200);assert.equal(requests.filter(x=>x.startsWith('/api/unified-stream?')).length,count);
  await page.locator('#stream-search').fill('test');await sleep(400);assert.ok(!requests.filter(x=>x.startsWith('/api/unified-stream?')).at(-1).includes('before='));
  customStream=null;
 })
 await run('slow initial dashboard can stop retry and time out',async()=>{
  await reset();holdState=true;await page.goto('http://hg.test/');
  const first=await wait(()=>pending.find(x=>x.type==='state'),'missing blocked state request');
  assert.equal(await page.locator('h1').innerText(),'工作台');
  assert.ok(await page.locator('#cancel-state-read').isVisible());
  await snap('initial-loading-visible');
  await page.locator('#cancel-state-read').click();await sleep(100);
  assert.match(await page.locator('#notice').innerText(),/停止等待/);assert.ok(await page.locator('#refresh').isEnabled());
  holdState=false;await page.locator('[data-retry-state]').click();await page.locator('.desk-summary').waitFor();await sleep(100);
  try{await first.release()}catch{}
  // Drive only the browser clock; no 15-second real pause or production calls.
  await page.clock.install();holdState=true;await page.goto('http://hg.test/');
  await page.locator('#cancel-state-read').waitFor();
  await page.clock.fastForward(15500);
  await page.locator('[data-retry-state]').waitFor();assert.match(await page.locator('#notice').innerText(),/读取超时/);assert.ok(await page.locator('#refresh').isEnabled());
  await snap('initial-timeout-retry');
  holdState=false;await page.locator('[data-retry-state]').click();await page.locator('.desk-summary').waitFor();
 })
 if(!selected && errors.length) results.push({name:'page errors',ok:false,reason:errors.join('; ')})
 console.log(JSON.stringify({checked,results,errors,posts,shots},null,2))
 if(results.some(x=>!x.ok))process.exitCode=1
 await browser.close()
})().catch(e=>{console.error(e);process.exit(1)})
