import {mockApiFetch} from './helpers/mockHttp.js';
import test from 'node:test';
import assert from 'node:assert/strict';
import {normalizeCameras,normalizeMonitor,normalizeEvents,cameraSlots,startMonitor,stopMonitor,probeCameraSnapshot,cameraStreamUrl,cameraSnapshotUrl,acknowledgeEvent} from '../src/services/api.js';
import {attachCameraAnalysis,canStartGlobal,canStopGlobal,cameraChangeNeedsStop,filterStreamStates,VIDEO_FRESH_MS} from '../src/data/multicamera.js';
import {waitForSnapshot} from '../src/services/snapshotRetry.js';
import {mergeEvents} from '../src/hooks/useVisionWarden.js';
if(typeof globalThis.fetch!=='function')globalThis.fetch=()=>{};
const rawCameras=[5,6].map((id,index)=>({id,position:index+1,name:`Camera ${id}`,location:'Room',enabled:true,stream_supported:true,runtime_status:'STOPPED',analysis_status:'STOPPED',capture_status:'CONNECTED',video_available:true,frame_age_ms:20,capture_frame_seq:100}));
const monitor=(status='STOPPED',extra={})=>normalizeMonitor({status,monitoring_enabled:status!=='STOPPED',session_id:status==='STOPPED'?null:'global',cameras:[5,6].map(camera_id=>({camera_id,status,session_id:status==='RUNNING'?`worker-${camera_id}`:null})),...extra});
const attach=(cameras,m)=>cameras.map(c=>attachCameraAnalysis(c,m));

test('two non-1 IDs simultaneously have clean video with AI OFF; position never routes requests',()=>{
  const cameras=normalizeCameras(rawCameras),m=monitor();
  assert.deepEqual(attach(cameras,m).map(c=>[c.id,c.connected,c.analysisStatus]),[[5,true,'STOPPED'],[6,true,'STOPPED']]);
  assert.equal(canStartGlobal(m,cameras),true);assert.equal(canStopGlobal(m),false);
  assert.equal(cameraStreamUrl(6,'preview'),'/api/cameras/6/stream.mjpg?view=preview');assert.equal(cameraSnapshotUrl(5),'/api/cameras/5/snapshot.jpg');
  const swapped=normalizeCameras(rawCameras.map(c=>({...c,position:3-c.position})));
  assert.equal(cameraSlots(swapped)[0].id,6);assert.equal(cameraSlots(swapped)[1].id,5);
});
test('Start and Stop are single global POSTs; Stop preserves both independent captures',async t=>{
  const calls=[];mockApiFetch(t,async(url,options)=>{calls.push([url,options.method]);return {ok:true,status:200,json:async()=>({status:url.endsWith('start')?'RUNNING':'STOPPED',monitoring_enabled:url.endsWith('start'),cameras:[5,6].map(camera_id=>({camera_id,status:url.endsWith('start')?'RUNNING':'STOPPED'}))})};});
  const started=normalizeMonitor(await startMonitor());assert.equal(canStartGlobal(started,normalizeCameras(rawCameras)),false);assert.equal(canStopGlobal(started),true);
  const stopped=normalizeMonitor(await stopMonitor());assert.equal(stopped.monitoringEnabled,false);
  assert.deepEqual(attach(normalizeCameras(rawCameras),stopped).map(c=>c.connected),[true,true]);
  assert.deepEqual(calls,[['/api/monitor/start','POST'],['/api/monitor/stop','POST']]);
});
test('partial worker failure preserves both videos and the other analysis; global ERROR can be stopped',()=>{
  const m=monitor('RUNNING',{running_cameras:1,failed_cameras:1,cameras:[{camera_id:5,status:'RUNNING',session_id:'a',observation_available:true,people_detected:1},{camera_id:6,status:'ERROR',error:'private error text'}]});
  const [a,b]=attach(normalizeCameras(rawCameras),m);
  assert.equal(a.connected,true);assert.equal(a.analysisStatus,'RUNNING');assert.equal(b.connected,true);assert.equal(b.analysisStatus,'ERROR');assert.equal(m.failedCameras,1);
  assert.ok(!JSON.stringify(m).includes('private'));
  assert.equal(canStopGlobal(monitor('ERROR',{monitoring_enabled:true})),true);
});
test('workers with optional fields are accepted; missing observation never becomes zero people',()=>{
  const m=monitor('RUNNING',{cameras:[{camera_id:5,status:'RUNNING',observation_available:false,people_detected:null,tracks:[{id:1}]},{camera_id:6}]});
  const cards=attach(normalizeCameras(rawCameras),m);
  assert.equal(cards[0].peopleDetected,null);assert.deepEqual(cards[0].tracks,[]);assert.equal(cards[0].observationAvailable,false);
  assert.equal(m.cameras[1].status,'UNKNOWN');
});
test('video and observations expire independently, without affecting another camera or resolving events',()=>{
  const cams=normalizeCameras(rawCameras),m=monitor('RUNNING',{cameras:[{camera_id:5,status:'RUNNING',session_id:'a',observation_available:true,people_detected:1,tracks:[{id:1}]},{camera_id:6,status:'RUNNING',session_id:'b'}]});
  const missing=attachCameraAnalysis({...cams[0],videoAvailable:false,captureStatus:'RECONNECTING'},m);
  assert.equal(missing.connected,false);assert.equal(attachCameraAnalysis(cams[1],m).connected,true);
  const stale=attachCameraAnalysis(cams[0],m,{now:Date.now()+VIDEO_FRESH_MS+1});assert.equal(stale.connected,false);assert.equal(stale.peopleDetected,null);assert.deepEqual(stale.tracks,[]);
  const event={id:81,cameraId:5,status:'ASSISTED',statusSource:'MANUAL',statusUpdatedAt:'2026-10-13T12:01:00Z'};
  assert.equal(mergeEvents([event],[{...event,status:'UNKNOWN',statusSource:'AUTO',statusUpdatedAt:'2026-10-13T12:00:00Z'}])[0].status,'ASSISTED');
});
test('tracking IDs are namespaced by camera and worker session; engine event IDs never route SQLite APIs',async t=>{
  const m=monitor('RUNNING',{cameras:[5,6].map(camera_id=>({camera_id,status:'RUNNING',session_id:`session-${camera_id}`,observation_available:true,people_detected:1,tracks:[{id:1,event_id:1}]}))});
  const first=m.cameras[0].tracks[0],second=m.cameras[1].tracks[0];assert.notEqual(first.key,second.key);assert.equal(first.event_id,undefined);
  const next=monitor('RUNNING',{cameras:[{camera_id:5,status:'RUNNING',session_id:'new-session',observation_available:true,people_detected:1,tracks:[{id:1}]}]});
  assert.notEqual(next.cameras[0].tracks[0].key,first.key);
  const event=normalizeEvents([{id:101,camera_id:6,status:'FALL_DETECTED',detected_at:'2026-10-13T12:00:00Z'}])[0];
  mockApiFetch(t,async(url)=>{assert.equal(url,'/api/events/101/acknowledge');return {ok:true,status:200,json:async()=>({})};});await acknowledgeEvent(event.id);
});
test('deletion and recreation prune stream states and workers without reusing an old ID',()=>{
  const cameras=normalizeCameras([{...rawCameras[0],id:9},rawCameras[1]]);
  assert.deepEqual(filterStreamStates({'5':'live','6':'live'},cameras),{'6':'live'});
  const newCard=attachCameraAnalysis(cameras[0],monitor('RUNNING',{cameras:[{camera_id:5,status:'RUNNING',session_id:'old',observation_available:true,people_detected:3,tracks:[{id:1}]}]}));
  assert.equal(newCard.workerSession,null);assert.deepEqual(newCard.tracks,[]);assert.equal(newCard.peopleDetected,null);assert.equal(cameraSlots(cameras)[0].id,9);
});
test('metadata can be edited during global AI but runtime changes require global Stop',()=>{
  const active=monitor('ERROR',{monitoring_enabled:true}),camera=normalizeCameras(rawCameras)[0];
  assert.equal(cameraChangeNeedsStop(active,camera,{name:'New',location:'New',position:3,enabled:true},'update'),false);
  for(const body of [{enabled:false},{connection:{}},{source_url:'rtsp://host/live'}])assert.equal(cameraChangeNeedsStop(active,camera,body,'update'),true);
  assert.equal(cameraChangeNeedsStop(active,camera,{},'delete'),true);
  assert.equal(cameraChangeNeedsStop(active,{...camera,enabled:false},{},'delete'),false);
  assert.equal(cameraChangeNeedsStop(active,null,{enabled:true},'create'),true);assert.equal(cameraChangeNeedsStop(active,null,{enabled:false},'create'),false);
  assert.equal(cameraChangeNeedsStop(monitor(),camera,{enabled:false},'update'),false);
});
test('snapshot 503 retries are bounded and 404/409 do not retry',async t=>{
  let calls=0;mockApiFetch(t,async(url)=>{assert.equal(url,'/api/cameras/6/snapshot.jpg');calls++;return {status:calls<3?503:200};});
  const result=await waitForSnapshot(6,{wait:async()=>{}});assert.equal(result.available,true);assert.equal(calls,3);
  for(const status of [404,409]){let attempts=0;const terminal=await waitForSnapshot(6,{probe:async()=>{attempts++;return {status,available:false,terminal:true};},wait:async()=>{}});assert.equal(terminal.terminal,true);assert.equal(attempts,1);}
  let attempts=0;await waitForSnapshot(5,{probe:async()=>{attempts++;return {status:503,available:false,terminal:false};},wait:async()=>{}});assert.equal(attempts,4);
});
test('snapshot cancellation stops subsequent requests on removal, disablement or reset',async()=>{
  const controller=new AbortController();controller.abort();let calls=0;
  await assert.rejects(waitForSnapshot(5,{signal:controller.signal,probe:async()=>{calls++;return {available:true};}}),{name:'AbortError'});assert.equal(calls,0);
});
