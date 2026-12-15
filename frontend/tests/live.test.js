import {mockApiFetch} from './helpers/mockHttp.js';
import test from 'node:test';
import assert from 'node:assert/strict';
import { normalizeEvents,normalizeCameras,acknowledgeEvent,saveSettings,savePreferences,clearQuickView,createCamera,updateCamera,deleteCamera } from '../src/services/api.js';
import { mergeEvents } from '../src/hooks/useVisionWarden.js';
const row={id:1,camera_id:1,detected_at:'2026-10-09T12:00:00-03:00',status:'ON_GROUND',confidence:.92,status_source:'AUTO',acknowledged_at:null};
if(typeof globalThis.fetch!=='function')globalThis.fetch=()=>{};
test('physical state and acknowledgement remain independent; UNKNOWN is never recovered',()=>{
  const events=normalizeEvents([{...row,status:'UNKNOWN',acknowledged_at:'2026-10-09T12:02:00-03:00'}]);
  assert.equal(events[0].status,'UNKNOWN');assert.ok(events[0].acknowledgedAt);assert.equal(events[0].confidence,92);
  assert.equal(normalizeEvents([{...row,confidence:null}])[0].confidence,null);
  assert.equal(normalizeEvents([{...row,status:'ASSISTED'}])[0].status,'ASSISTED');
  assert.equal(normalizeEvents([row])[0].status,'FALL_DETECTED');
  assert.throws(()=>normalizeEvents([{...row,status:'RESOLVED'}]));
});
test('WebSocket updates deduplicate records and keep older HTTP history',()=>{
  const initial=normalizeEvents([row,{...row,id:2}]);
  const next=mergeEvents(initial,normalizeEvents([{...row,id:2,status:'RECOVERED'},{...row,id:3}]));
  assert.deepEqual(next.map(e=>e.id),[3,2,1]);assert.equal(next[1].status,'RECOVERED');assert.equal(mergeEvents(next,normalizeEvents([{...row,id:3}])).length,3);
});
test('independent preview is explicitly declared, not inferred from enabled or stale detector metrics',()=>{
  const c={id:1,position:1,name:"Cámara",location:'Room',enabled:1,stream_supported:true,runtime_status:'STOPPED'};
  assert.equal(normalizeCameras([c])[0].independentVideo,false);
  const [preview]=normalizeCameras([{...c,video_available:true}]);assert.equal(preview.independentVideo,true);assert.equal(preview.videoAvailable,true);
});
test('real mutations use JSON; Clear never deletes events; email does not send or change thresholds',async t=>{
  const calls=[];mockApiFetch(t,async(url,options)=>{calls.push({url,method:options.method,body:options.body ? JSON.parse(options.body):undefined});return {ok:true,status:options.method==='DELETE'?204:200,json:async()=>({})};});
  await acknowledgeEvent(1);await saveSettings({notification_email:''});await savePreferences({only_alerts:true});await clearQuickView();await createCamera({name:'C',source_url:'rtsp://test',position:2,enabled:false});await updateCamera(2,{location:'Room'});assert.equal(await deleteCamera(2),null);
  assert.equal(calls[0].url,'/api/events/1/acknowledge');assert.equal(calls[0].body,undefined);
  assert.deepEqual(calls[1].body,{notification_email:''});assert.deepEqual(calls[2].body,{only_alerts:true});assert.equal(calls[3].url,'/api/preferences/clear-quick-view');
  assert.equal(calls.some(c=>c.url.includes('test-email')||c.url.includes('/resolve')),false);
  assert.equal(calls.filter(c=>c.method==='DELETE').length,1);assert.equal(calls[6].url,'/api/cameras/2');
});
