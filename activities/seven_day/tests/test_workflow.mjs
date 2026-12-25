import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

class Element {
  constructor(){this.children=[];this.handlers={};this.value='';this.textContent='';this.dataset={};this.classList={toggle(){}};this.hidden=false;this.disabled=false;this.records=[];}
  addEventListener(event,fn){this.handlers[event]=fn;}
  append(...items){this.children.push(...items);}
  replaceChildren(...items){this.children=items;}
  setAttribute(name,value){this[name]=value;}
  showModal(){this.open=true;} close(){this.open=false;} reset(){this.records=[];}
  click(){if(!this.disabled)return this.handlers.click?.();}
}
const flush=()=>new Promise(resolve=>setImmediate(resolve));
const all=(node,text,out=[])=>{if(node.textContent===text)out.push(node);for(const child of node.children||[])all(child,text,out);return out;};
const texts=(node,out=[])=>{if(typeof node.textContent==='string')out.push(node.textContent);for(const child of node.children||[])texts(child,out);return out;};
async function fixture(){
  const elements=new Map(),calls=[],get=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  get('seven-filter').value='all';
  const model={campaign:{active:true,ended:false,start_at:'2026-11-27T09:00:00+08:00',end_at:'2026-12-31T23:59:59+08:00',server_time:'2026-12-25T08:00:00+08:00'},
    settings:{signin_enabled:true,signin_time:'00:01',retry_interval_minutes:5,max_attempts:5},capabilities:{signin:true,draw:false,share:false,sms_claim:false},accounts:[],warning:''};
  const control={error:''};
  const fetch=async(url,options)=>{
    const body=options?.body?JSON.parse(options.body):undefined;calls.push({url,body});
    if(url==='/api/seven-day/status')return {ok:true,text:async()=>JSON.stringify(model)};
    if(url==='/api/seven-day/settings'){
      if(control.error)return {ok:false,text:async()=>JSON.stringify({error:control.error})};
      model.settings=body;return {ok:true,text:async()=>JSON.stringify({settings:body,message:'已保存'})};
    }
    if(url==='/api/seven-day/run')return {ok:true,text:async()=>JSON.stringify({message:'已加入队列'})};
    throw new Error('Unexpected API '+url);
  };
  vm.runInNewContext(fs.readFileSync(new URL('../static/seven-day.js',import.meta.url),'utf8'),{
    document:{getElementById:get,createElement:()=>new Element(),createTextNode:text=>Object.assign(new Element(),{textContent:text}),querySelectorAll:()=>[],hidden:false},
    window:{addEventListener(){},dispatchEvent(){}},CustomEvent:class{constructor(type){this.type=type;}},fetch,Date,Intl,setInterval(){},setTimeout(){},clearTimeout(){},requestAnimationFrame:fn=>fn(),
  });
  await flush();return {get,model,calls,control};
}

test('settings load and save retry minutes and max attempts as numbers',async()=>{
  const {get,calls}=await fixture();get('seven-configure').click();
  get('seven-signin-time').value='00:01';get('seven-retry-interval').value='2';get('seven-max-attempts').value='5';
  await get('seven-settings-form').handlers.submit({preventDefault(){}});
  assert.deepEqual(calls.find(c=>c.url==='/api/seven-day/settings').body,{
    signin_enabled:true,signin_time:'00:01',retry_interval_minutes:2,max_attempts:5,
  });
  assert.equal(get('seven-settings').open,false);
});

test('a rejected setting keeps the dialog open with entered values',async()=>{
  const {get,control}=await fixture();control.error='每日最多 1–100 次';get('seven-configure').click();
  get('seven-max-attempts').value='101';
  await get('seven-settings-form').handlers.submit({preventDefault(){}});
  assert.equal(get('seven-settings').open,true);
  assert.equal(get('seven-settings-error').textContent,control.error);
  assert.equal(get('seven-max-attempts').value,'101');
});

test('row shows official progress and only refreshes when draw/share are unconnected',async()=>{
  const {get,model,calls}=await fixture();
  model.accounts=[{id:'a',name:'1311',phone_masked:'152****1311',status:'active',last_run:'2026-12-25T08:00:00+08:00',
    observation:{eligible:true,checked_today:false,days:2,dates:['20261224','20261223'],chances:2,draw_limit:2,
      tier_label:'V0-V3',activity_name:'7日打卡三期签到活动-V0-V3',nodes:[{day:3,amount:.5,claimed:false,sold_out:false,stock:8}],
      checked_today:false,completed:false,claimed:false},message:'官方记录显示今日尚未打卡'}];
  get('seven-refresh').click();await flush();
  assert.equal(all(get('seven-accounts'),'查询').length,1);
  assert.equal(all(get('seven-accounts'),'打卡').length,1);
  assert.equal(all(get('seven-accounts'),'打卡')[0].disabled,false);
  assert.ok(texts(get('seven-accounts')).some(x=>x.includes('抽奖与分享写接口本期未接通')));
  all(get('seven-accounts'),'查询')[0].click();await flush();
  assert.deepEqual(calls.filter(c=>c.body),[{url:'/api/seven-day/run',body:{id:'a',kind:'refresh'}}]);
});

test('ended campaign disables submission controls and shows official warning',async()=>{
  const {get,model}=await fixture();
  model.campaign={...model.campaign,active:false,ended:true,notice:'活动已结束'};
  await get('seven-refresh').click();await flush();
  assert.equal(get('seven-ended').hidden,false);
  assert.equal(get('seven-configure').disabled,true);
  assert.match(get('seven-warning').textContent,/活动已结束/);
});
