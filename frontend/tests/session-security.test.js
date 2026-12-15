import test from 'node:test';
import assert from 'node:assert/strict';
import {createSessionClient,createWsPolicyBudget} from '../src/services/session.js';
const response=(body={},status=200)=>({status,ok:status>=200&&status<300,json:async()=>body});

test('concurrent API and media requests wait for one independent bootstrap with no body',async()=>{
  const calls=[];let release;
  const client=createSessionClient({fetchImpl:async(url,options)=>{
    calls.push({url,options});
    if(url==='/api/session')return new Promise(resolve=>{release=()=>resolve(response({session_token:'test-capability-A'}));});
    assert.equal(options.headers['X-VisionWarden-Session'],'test-capability-A');assert.equal(options.credentials,'include');return response();
  }});
  const requests=[client.authorizedFetch('/api/cameras'),client.authorizedFetch('/api/events'),client.authorizedFetch('/api/cameras/6/snapshot.jpg')];
  for(let turn=0;!release&&turn<20;turn++)await Promise.resolve();
  assert.equal(calls.length,1);assert.equal(calls[0].options.method,'POST');assert.equal(calls[0].options.body,undefined);assert.equal(calls[0].options.headers['X-VisionWarden-Bootstrap'],'1');assert.equal(calls[0].options.credentials,'include');
  release();await Promise.all(requests);assert.equal(calls.length,4);assert.ok(calls.every(call=>!call.url.includes('test-capability')));
});
test('simultaneous 401s after backend restart share a single renewed bootstrap',async()=>{
  let bootstraps=0,queries=0;
  const client=createSessionClient({fetchImpl:async(url,options)=>{
    if(url==='/api/session')return response({session_token:++bootstraps===1?'old-test-capability':'new-test-capability'});
    queries++;return response({},options.headers['X-VisionWarden-Session']==='old-test-capability'?401:200);
  }});
  const results=await Promise.all([client.authorizedFetch('/api/cameras'),client.authorizedFetch('/api/events')]);
  assert.ok(results.every(row=>row.status===200));assert.equal(bootstraps,2);assert.equal(queries,4);
});
test('a rejected query retries at most once, then blocks repeated bootstrap storms',async()=>{
  let bootstraps=0,queries=0;
  const client=createSessionClient({fetchImpl:async url=>{if(url==='/api/session')return response({session_token:`test-${++bootstraps}`});queries++;return response({},401);}});
  await assert.rejects(client.authorizedFetch('/api/settings'),error=>error.status===401);
  assert.equal(queries,2);assert.equal(bootstraps,2);
  await assert.rejects(client.authorizedFetch('/api/settings'));assert.equal(queries,2);assert.equal(bootstraps,2);
});
test('mutations do not replay on network loss, timeout-like errors or 5xx',async()=>{
  for(const outcome of ['network','timeout',500,503]){
    let operations=0;
    const client=createSessionClient({fetchImpl:async(url,options)=>{
      if(url==='/api/session')return response({session_token:'test-capability'});
      operations++;assert.equal(options.method,'POST');
      if(typeof outcome==='string')throw new Error('Simulated transport failure');return response({},outcome);
    }});
    if(typeof outcome==='string')await assert.rejects(client.authorizedFetch('/api/events/99/resolve',{method:'POST'}));else assert.equal((await client.authorizedFetch('/api/events/99/resolve',{method:'POST'})).status,outcome);
    assert.equal(operations,1);
  }
});
test('bootstrap Origin/Host rejection is sanitized and not automatically retried',async()=>{
  let calls=0;const client=createSessionClient({fetchImpl:async()=>{calls++;return response({detail:'private backend exception'},403);}});
  await assert.rejects(client.prepare(),error=>error.status===403&&!error.message.includes('private'));
  await assert.rejects(client.prepare());assert.equal(calls,1);
});
test('one aborted consumer cannot cancel the shared session for other requests',async()=>{
  let release,calls=0;const controller=new AbortController();
  const client=createSessionClient({fetchImpl:async()=>{calls++;return new Promise(resolve=>{release=()=>resolve(response({session_token:'test-capability'}));});}});
  const first=client.prepare(controller.signal),second=client.prepare();const cancelled=assert.rejects(first,{name:'AbortError'});
  for(let turn=0;!release&&turn<20;turn++)await Promise.resolve();controller.abort();release();await cancelled;assert.equal(await second,true);assert.equal(calls,1);
  const aborted=new AbortController();aborted.abort();await assert.rejects(client.authorizedFetch('/api/events',{signal:aborted.signal}),{name:'AbortError'});assert.equal(calls,1);
});
test('session notifications contain only readiness and version, never the capability',async()=>{
  const notifications=[];const client=createSessionClient({fetchImpl:async()=>response({session_token:'sensitive-test-capability'})});
  const unsubscribe=client.subscribe(state=>notifications.push(state));await client.prepare();await client.renew();unsubscribe();
  assert.equal(notifications.at(-1).ready,true);assert.ok(!JSON.stringify(notifications).includes('sensitive-test-capability'));
  assert.ok(notifications.some(row=>row.ready===false));
});
test('WS 1008 permits one renewal before a healthy message, not an unlimited origin retry',()=>{
  const budget=createWsPolicyBudget();assert.equal(budget.take(),true);assert.equal(budget.take(),false);assert.equal(budget.take(),false);budget.healthy();assert.equal(budget.take(),true);
});

test('absolute API URLs cannot mix localhost and 127.0.0.1 cookie sites',async t=>{
  const previous=Object.getOwnPropertyDescriptor(globalThis,'window');
  Object.defineProperty(globalThis,'window',{configurable:true,value:{location:{href:'http://127.0.0.1:5173/',hostname:'127.0.0.1',protocol:'http:'}}});
  t.after(()=>{if(previous)Object.defineProperty(globalThis,'window',previous);else delete globalThis.window;});
  let calls=0;
  const mismatched=createSessionClient({baseUrl:'http://localhost:8000',fetchImpl:async()=>{calls++;return response();}});
  await assert.rejects(mismatched.prepare(),error=>error.code==='SESSION_HOST_MISMATCH');assert.equal(calls,0);
  const same=createSessionClient({baseUrl:'http://127.0.0.1:8000',fetchImpl:async()=>{calls++;return response({session_token:'test-capability'});}});
  assert.equal(await same.prepare(),true);assert.equal(calls,1);
});

test('a synchronous bootstrap transport failure leaves a later attempt possible',async()=>{
  let calls=0;
  const client=createSessionClient({fetchImpl:()=>{if(++calls===1)throw new Error('private transport details');return Promise.resolve(response({session_token:'test-capability'}));}});
  await assert.rejects(client.prepare(),error=>!error.message.includes('private'));
  assert.equal(await client.prepare(),true);assert.equal(calls,2);
});
