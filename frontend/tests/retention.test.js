import {mockApiFetch} from './helpers/mockHttp.js';
import test from 'node:test';
import assert from 'node:assert/strict';
import {resolveEvent,getEventDetail,getRetention} from '../src/services/api.js';
import {oldCaseAtClosure,reconcileEvents,reconcileLiveWindow,RETENTION_NOTICE} from '../src/data/retention.js';
import {mergeEvents} from '../src/hooks/useVisionWarden.js';
const event={id:99,camera_id:6,status:'ASSISTED',status_source:'MANUAL',detected_at:'2026-08-01T12:00:00-03:00',status_updated_at:'2026-08-01T12:03:00-03:00',acknowledged_at:null,resolved_at:null};
test('explicit closure uses global SQLite ID and changes neither acknowledgement nor physical state',async t=>{
  let calls=0;mockApiFetch(t,async(url,options)=>{calls++;assert.equal(url,'/api/events/99/resolve');assert.equal(options.method,'POST');assert.equal(options.body,undefined);assert.equal(options.credentials,'include');assert.ok(options.headers['X-VisionWarden-Session']);return {ok:true,status:200,json:async()=>({...event,resolved_at:'2026-10-13T12:00:00-03:00'})};});
  const closed=await resolveEvent(99);assert.ok(closed.resolvedAt);assert.equal(closed.status,'ASSISTED');assert.equal(closed.statusSource,'MANUAL');assert.equal(closed.acknowledgedAt,null);assert.equal(calls,1);
});
test('closure is not declared successful without a valid resolved_at or the correct ID',async t=>{
  const mock=mockApiFetch(t,async()=>({ok:true,status:200,json:async()=>event}));
  await assert.rejects(resolveEvent(99),/did not confirm/);
  mock.mock.mockImplementation(async()=>({ok:true,status:200,json:async()=>({...event,id:100,resolved_at:'2026-10-13T12:00:00Z'})}));
  await assert.rejects(resolveEvent(99),/did not confirm/);
});
test('retention age is 60 fulfilled days from detection with offsets, never from closure',()=>{
  const detected='2026-08-01T12:00:00-03:00',boundary=Date.parse(detected)+60*86400000;
  assert.equal(oldCaseAtClosure({detectedAt:detected},boundary),true);assert.equal(oldCaseAtClosure({detectedAt:detected},boundary-1),false);
  assert.equal(oldCaseAtClosure({detectedAt:'invalid'},boundary),false);assert.equal(oldCaseAtClosure({detectedAt:detected,resolvedAt:new Date(boundary).toISOString()},boundary),true);
  assert.match(RETENTION_NOTICE,/pendientes se conservan hasta cerrarlos/);
});
test('authoritative HTTP history removes purged rows rather than reviving an old cache',()=>{
  const old=[{id:1,status:'RECOVERED'},{id:2,status:'ASSISTED'}];
  assert.deepEqual(reconcileEvents(old,[old[1]],mergeEvents).map(row=>row.id),[2]);assert.deepEqual(reconcileEvents(old,[],mergeEvents),[]);
});

test('an older live response cannot reopen a confirmed closed case',()=>{
  const closed={id:99,status:'ASSISTED',statusSource:'MANUAL',statusUpdatedAt:'2026-10-13T12:03:00Z',resolvedAt:'2026-10-13T12:04:00Z'};
  const stale={...closed,status:'RECOVERED',statusSource:'AUTOMATIC',statusUpdatedAt:'2026-10-13T12:00:00Z',resolvedAt:null};
  const [merged]=mergeEvents([closed],[stale]);
  assert.equal(merged.resolvedAt,closed.resolvedAt);assert.equal(merged.status,'ASSISTED');
  assert.deepEqual(reconcileEvents([closed],[],mergeEvents),[]);
});
test('limited WebSocket windows prune missing recent rows but preserve older history until HTTP',()=>{
  const old=Array.from({length:35},(_,index)=>({id:index+1,status:'RECOVERED'}));
  const window=old.filter(row=>row.id!==31).slice(-20);
  const next=reconcileLiveWindow(old,window,mergeEvents);assert.equal(next.some(row=>row.id===31),false);assert.equal(next.some(row=>row.id===1),true);
  assert.deepEqual(reconcileLiveWindow(old,[old[0]],mergeEvents).map(row=>row.id),[1]);
});
test('RETENTION_CLEANUP_PENDING shows safe policy information without internal paths or auto reset',async t=>{
  const calls=[];mockApiFetch(t,async(url)=>{calls.push(url);return {ok:true,status:200,json:async()=>({event_retention_days:60,event_age_from:'detected_at',preserve_unresolved:true,error_code:'RETENTION_CLEANUP_PENDING',internal_path:'private path',exception:'private exception'})};});
  assert.deepEqual(await getRetention(),{available:true,pending:true});assert.deepEqual(calls,['/api/maintenance/retention']);
});
test('a selected case returning 404 is an explicit unavailable response, not an old-storage fallback',async t=>{
  mockApiFetch(t,async()=>({ok:false,status:404,json:async()=>({detail:'private internal error'})}));
  await assert.rejects(getEventDetail(99),error=>error.status===404&&!error.message.includes('private'));
});
