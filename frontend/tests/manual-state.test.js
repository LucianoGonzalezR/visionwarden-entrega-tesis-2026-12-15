import {mockApiFetch} from './helpers/mockHttp.js';
import test from 'node:test';
import assert from 'node:assert/strict';
import {getCapabilities,changeEventStatus,savePosePreference} from '../src/services/api.js';
import {mergeEvents} from '../src/hooks/useVisionWarden.js';
import {eventStateValues,activeEvent,completedEvent} from '../src/data/eventStates.js';
if(typeof globalThis.fetch!=='function')globalThis.fetch=()=>{};
test('manual state selector activates only when Python declares the contract',async t=>{
  const mock=mockApiFetch(t,async()=>({ok:true,status:200,json:async()=>({paths:{}})}));
  assert.equal((await getCapabilities()).manualStatus,false);
  mock.mock.mockImplementation(async()=>({ok:true,status:200,json:async()=>({paths:{'/api/events/{id}/status':{patch:{requestBody:{content:{'application/json':{schema:{$ref:'#/components/schemas/StatusChange'}}}}}}},components:{schemas:{StatusChange:{properties:{status:{enum:eventStateValues}}}}}})}));
  assert.equal((await getCapabilities()).manualStatus,true);
});
test('manual changes are persisted separately from recognition, with confirmed physical state',async t=>{
  let calls=0;mockApiFetch(t,async(url,options)=>{calls++;assert.equal(url,'/api/events/7/status');assert.equal(options.method,'PATCH');assert.deepEqual(JSON.parse(options.body),{status:'RECOVERED'});return {ok:true,status:200,json:async()=>({id:7,camera_id:1,detected_at:'2026-10-09T12:00:00-03:00',status:'RECOVERED',status_source:'MANUAL',status_updated_at:'2026-10-09T12:03:00-03:00',acknowledged_at:null})};});
  const result=await changeEventStatus(7,'RECOVERED');assert.equal(result.status,'RECOVERED');assert.equal(result.statusSource,'MANUAL');assert.equal(result.acknowledgedAt,null);
  await assert.rejects(changeEventStatus(7,'RESOLVED'),/estado del evento no es válido/);assert.equal(calls,1);
});
test('exactly four final states determine active camera warnings',()=>{
  assert.deepEqual(eventStateValues,['FALL_DETECTED','RECOVERED','ASSISTED','UNKNOWN']);
  for(const status of eventStateValues){assert.equal(activeEvent({status}),status==='FALL_DETECTED'||status==='UNKNOWN');assert.equal(completedEvent({status}),status==='RECOVERED'||status==='ASSISTED');}
});
test('an older automatic packet cannot undo a confirmed manual state',()=>{
  const manual={id:7,status:'ASSISTED',statusSource:'MANUAL',statusUpdatedAt:'2026-10-09T12:03:00-03:00',acknowledgedAt:null};
  const old={...manual,status:'FALL_DETECTED',statusSource:'AUTO',statusUpdatedAt:'2026-10-09T12:02:00-03:00'};
  assert.equal(mergeEvents([manual],[old])[0].status,'ASSISTED');
});
test('pose preference changes only visual preferences and requires read-back confirmation',async t=>{
  const calls=[];mockApiFetch(t,async(url,options)=>{calls.push({url,method:options.method,body:options.body?JSON.parse(options.body):null});return {ok:true,status:200,json:async()=>({only_alerts:false,last_cleared_event_id:0,show_keypoints:false})};});
  assert.equal((await savePosePreference(false)).show_keypoints,false);
  assert.deepEqual(calls,[{url:'/api/preferences',method:'PATCH',body:{show_keypoints:false}},{url:'/api/preferences',method:'GET',body:null}]);
});
test('unsupported preference is not reported as saved when FastAPI ignores the new field',async t=>{
  mockApiFetch(t,async()=>({ok:true,status:200,json:async()=>({only_alerts:false,last_cleared_event_id:0})}));
  await assert.rejects(savePosePreference(false),/no confirmó/);
});
test('failed manual update does not invent a saved state',async t=>{
  mockApiFetch(t,async()=>({ok:false,status:422}));
  await assert.rejects(changeEventStatus(7,'ASSISTED'),/HTTP 422/);
});
