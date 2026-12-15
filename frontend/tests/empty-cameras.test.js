import {mockApiFetch} from './helpers/mockHttp.js';
import test from 'node:test';
import assert from 'node:assert/strict';
import {normalizeCameras,normalizeEvents,normalizeMonitor,cameraSlots,eventSnapshot,getEventSnapshot} from '../src/services/api.js';
import {createFallbackGate,mergeEvents} from '../src/hooks/useVisionWarden.js';
if(typeof globalThis.fetch!=='function')globalThis.fetch=()=>{};
const orphan={id:4,camera_id:null,status:'RECOVERED',detected_at:'2026-10-09T23:12:53-03:00',status_source:'AUTO'};

test('deleting all cameras preserves historical events with nullable camera references',()=>{
  const cameras=cameraSlots(normalizeCameras([]));
  assert.equal(cameras.filter(c=>c.configured).length,0);
  assert.equal(cameras.every(c=>c.configured),false);
  const events=normalizeEvents([orphan,{...orphan,id:3,status:'ASSISTED'}]);
  assert.equal(events.length,2);assert.equal(events[0].cameraId,null);
  assert.deepEqual(mergeEvents(events,events).map(e=>e.id),[4,3]);
  assert.equal(eventSnapshot([orphan]).error,'');
});

test('a stopped detector can explicitly have no selected camera',()=>{
  const monitor={status:'STOPPED',camera_id:null,session_id:null,frame_seq:0,error:null};
  assert.equal(normalizeMonitor(monitor).status,'STOPPED');
  assert.equal(normalizeMonitor(monitor).cameraId,null);
  assert.throws(()=>normalizeMonitor({...monitor,status:'RUNNING'}));
});

test('malformed history is isolated instead of becoming an offline camera backend',async t=>{
  const snapshot=eventSnapshot([{...orphan,status:'BROKEN'}]);
  assert.equal(snapshot.events,null);assert.match(snapshot.error,/configuración de cámaras sigue disponible/);
  mockApiFetch(t,async()=>({ok:true,status:200,json:async()=>[{...orphan,camera_id:'invalid'}]}));
  assert.equal((await getEventSnapshot()).events,null);
  assert.equal(normalizeEvents([]).length,0);
});

test('repeated bad WebSocket messages cannot trigger an HTTP refresh storm',()=>{
  const allow=createFallbackGate();
  assert.equal(allow(0),true);
  for(const time of [100,500,1000,10000,24999])assert.equal(allow(time),false);
  assert.equal(allow(25000),true);assert.equal(allow(25001),false);
});
