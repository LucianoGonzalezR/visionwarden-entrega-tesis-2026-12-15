import {mockApiFetch} from './helpers/mockHttp.js';
import test from 'node:test';
import assert from 'node:assert/strict';
import { normalizeCameras, normalizeMonitor, cameraSlots, request, startMonitor, stopMonitor, ApiError } from '../src/services/api.js';

const camera={id:1,position:1,name:'Test camera',location:'Test location',enabled:1,stream_supported:true,runtime_status:'STOPPED',source_url:'rtsp://private:secret@camera/stream'};
const monitor={status:'STOPPED',camera_id:1,session_id:null,frame_seq:0,error:null};
// Some local Node builds disable experimental fetch. These are HTTP boundary
// tests: provide a fake transport rather than depending on Node's browser APIs.
if (typeof globalThis.fetch !== 'function') globalThis.fetch=()=>{throw new Error('No test transport configured');};
const response=(body,status=200)=>({ok:status>=200 && status<300,status,json:async()=>JSON.parse(body)});

test('enabled cameras are not implicitly connected and credentials are discarded',()=>{
  const [result]=normalizeCameras([camera]);
  assert.equal(result.enabled,true);
  assert.equal(result.connected,undefined);
  assert.equal(result.source_url,undefined);
  assert.equal(JSON.stringify(result).includes('secret'),false);
  const slots=cameraSlots([result]);
  assert.equal(slots.length,4);
  assert.equal(slots[1].configured,false);
});
test('stream support is declared by the backend, independent of grid position',()=>{
  const [result]=normalizeCameras([{...camera,id:2,position:2,stream_supported:false}]);
  assert.equal(result.streamSupported,false);
  assert.equal(normalizeCameras([{...camera,id:2,position:2}])[0].streamSupported,true);
});

test('a recreated camera retains its database ID and grid slot without inventing video support',()=>{
  const [result]=normalizeCameras([{...camera,id:2,position:1,stream_supported:false,runtime_status:'NOT_IMPLEMENTED',video_available:false}]);
  assert.equal(cameraSlots([result])[0].id,2);
  assert.equal(cameraSlots([result])[0].configured,true);
  assert.equal(result.streamSupported,false);
  assert.equal(result.videoAvailable,false);
});
test('unexpected camera and monitor contracts are rejected',()=>{
  assert.throws(()=>normalizeCameras({cameras:[camera]}),ApiError);
  assert.throws(()=>normalizeCameras([camera,{...camera,id:2}]),ApiError);
  assert.throws(()=>normalizeMonitor({...monitor,status:'imaginary'}),ApiError);
  assert.throws(()=>normalizeMonitor({...monitor,frame_seq:-1}),ApiError);
  assert.equal(normalizeMonitor(monitor).status,'STOPPED');
});
test('monitor transitions use POST and JSON results',async t=>{
  const calls=[];
  mockApiFetch(t,async(url,options)=>{calls.push({url,method:options.method});return response(JSON.stringify({...monitor,status:url.endsWith('/start')?'STARTING':'STOPPED'}));});
  assert.equal((await startMonitor()).status,'STARTING');
  assert.equal((await stopMonitor()).status,'STOPPED');
  assert.deepEqual(calls,[{url:'/api/monitor/start',method:'POST'},{url:'/api/monitor/stop',method:'POST'}]);
});
test('HTTP errors never expose backend exceptions or credentials',async t=>{
  mockApiFetch(t,async()=>response('private:secret',409));
  await assert.rejects(request('/api/monitor/start'),error=>error.status===409 && !error.message.includes('secret'));
});
test('malformed JSON and unavailable backend are explicit failures',async t=>{
  const mock=mockApiFetch(t,async()=>response('<html>Error</html>'));
  await assert.rejects(request('/api/cameras'),/respuesta inválida/);
  mock.mock.mockImplementation(async()=>{throw new TypeError('Failed to fetch');});
  await assert.rejects(request('/api/cameras'),/No se pudo conectar con el servicio local/);
});
test('cancelled requests pass an aborted signal and do not leak listeners',async t=>{
  const controller=new AbortController();controller.abort();
  mockApiFetch(t,async(_url,options)=>{assert.equal(options.signal.aborted,true);throw new DOMException('Aborted','AbortError');});
  await assert.rejects(request('/api/cameras',{signal:controller.signal}),{name:'AbortError'});
});
