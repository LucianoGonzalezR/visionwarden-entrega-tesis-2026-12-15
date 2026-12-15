import {mockApiFetch} from './helpers/mockHttp.js';
import test from 'node:test';
import assert from 'node:assert/strict';
import {request,normalizeMonitor,cameraSlots} from '../src/services/api.js';
import {RESET_TIMEOUT,createResetRunner,resetOperationalData,normalizeResetResult,clearedOperationalData,resetCategories} from '../src/services/operationalReset.js';
if(typeof globalThis.fetch!=='function')globalThis.fetch=()=>{};
const response=(body,status=200)=>({ok:status>=200&&status<300,status,json:async()=>body});
const complete={complete:true,retry_required:false,categories:Object.fromEntries(Object.keys(resetCategories).map(key=>[key,{ok:true,error_code:null}]))};

test('cancelling confirmation sends no reset request',async t=>{
  let calls=0;mockApiFetch(t,async()=>{calls++;return response(complete);});
  assert.equal(await createResetRunner().confirm(false),null);assert.equal(calls,0);
});
test('confirmed reset posts the exact payload once, and concurrent confirms are blocked',async t=>{
  let finish,calls=0,begins=0;
  mockApiFetch(t,async(url,options)=>{
    calls++;assert.equal(url,'/api/maintenance/reset');assert.equal(options.method,'POST');
    assert.equal(options.headers['Content-Type'],'application/json');assert.deepEqual(JSON.parse(options.body),{confirmation:'RESET_OPERATIONAL_DATA'});
    return new Promise(resolve=>{finish=()=>resolve(response(complete));});
  });
  const runner=createResetRunner();const operation=runner.confirm(true,{onBegin:()=>begins++});
  assert.equal(runner.running,true);assert.equal(await runner.confirm(true),null);
  for(let turn=0;!finish&&turn<20;turn++)await Promise.resolve();
  assert.equal(typeof finish,'function');finish();
  assert.equal((await operation).kind,'success');assert.equal(calls,1);assert.equal(begins,1);assert.equal(runner.running,false);
});
test('only HTTP 200 with complete strictly true is a complete reset',()=>{
  assert.equal(normalizeResetResult(200,complete).kind,'success');
  for(const [status,body] of [[201,complete],[503,complete],[200,{complete:'true'}],[200,{}],[200,{complete:false}]])assert.notEqual(normalizeResetResult(status,body).kind,'success');
});
test('partial HTTP 503 reports all categories; omissions and unknown codes are never successes',async t=>{
  const partial={complete:false,retry_required:true,categories:{resources:{ok:true},credentials:{ok:false,error_code:'CREDENTIAL_CLEANUP_PENDING',pending_count:2},logs:{ok:false,error_code:'secret arbitrary exception'}}};
  mockApiFetch(t,async()=>response(partial,503));
  const result=await resetOperationalData();assert.equal(result.kind,'partial');assert.equal(result.retryRequired,true);assert.equal(result.categories.length,7);
  assert.equal(result.categories.find(c=>c.key==='database').ok,false);assert.equal(result.categories.find(c=>c.key==='database').evaluated,false);
  assert.equal(result.categories.find(c=>c.key==='credentials').pendingCount,2);assert.ok(!JSON.stringify(result).includes('secret'));
  for(const code of ['__proto__','constructor','toString'])assert.equal(typeof normalizeResetResult(503,{complete:false,categories:{logs:{ok:false,error_code:code}}}).categories.find(c=>c.key==='logs').message,'string');
});
test('known codes have safe comprehensible messages, and RESET_BUSY is not success',async t=>{
  for(const code of ['REQUESTS_BUSY','RESOURCES_BUSY','UNSAFE_OPERATIONAL_PATH','DATABASE_RESET_FAILED','CREDENTIAL_CLEANUP_PENDING','FILE_CLEANUP_PENDING','DATABASE_FILES_PENDING']){
    const result=normalizeResetResult(503,{complete:false,categories:{resources:{ok:false,error_code:code}}});
    assert.ok(!result.categories[0].message.includes(code));assert.equal(result.categories[0].ok,false);
  }
  mockApiFetch(t,async()=>response({complete:false,retry_required:true,categories:{resources:{ok:false,error_code:'RESET_BUSY'}}},409));
  const result=await resetOperationalData();assert.equal(result.kind,'busy');assert.equal(result.retryRequired,true);
});
test('a partial result only retries after a new explicit confirmation',async t=>{
  let calls=0;mockApiFetch(t,async()=>{calls++;return response(calls===1?{complete:false,retry_required:true}:complete,calls===1?503:200);});
  const runner=createResetRunner();assert.equal((await runner.confirm(true)).kind,'partial');assert.equal(calls,1);
  await runner.confirm(false);assert.equal(calls,1);assert.equal((await runner.confirm(true)).kind,'success');assert.equal(calls,2);
});
test('reset uses 120 seconds while ordinary requests keep the eight-second timeout',async t=>{
  const delays=[];t.mock.method(globalThis,'setTimeout',(_fn,delay)=>{delays.push(delay);return 12345;});
  mockApiFetch(t,async()=>response(complete));
  await resetOperationalData();await request('/api/preferences');assert.deepEqual(delays,[RESET_TIMEOUT,8000,8000]);
});
test('timeout is uncertain, never success/cancellation, and never automatically reposted',async t=>{
  let timeout,calls=0;
  t.mock.method(globalThis,'setTimeout',(fn,delay)=>{if(delay===RESET_TIMEOUT)timeout=fn;return 12345;});
  mockApiFetch(t,async(_url,options)=>{
    calls++;return new Promise((_resolve,reject)=>{options.signal.addEventListener('abort',()=>reject(new DOMException('Aborted','AbortError')),{once:true});timeout();});
  });
  const result=await createResetRunner().confirm(true);assert.equal(result.kind,'uncertain');assert.equal(result.retryRequired,false);
  assert.match(result.message,/podría seguir/);assert.match(result.message,/No se canceló/);assert.equal(calls,1);
});
test('connection loss does not expose exceptions or resend the destructive request',async t=>{
  let calls=0;mockApiFetch(t,async()=>{calls++;throw new Error('private credential exception');});
  const result=await createResetRunner().confirm(true);assert.equal(result.kind,'uncertain');assert.ok(!result.message.includes('private'));assert.equal(calls,1);
});
test('post-success data drops all operational caches and allows a new camera with no Legacy',()=>{
  const state=clearedOperationalData();assert.deepEqual(state.cameras,[]);assert.deepEqual(state.events,[]);
  assert.equal(state.settings.notification_email,null);assert.equal(state.preferences.show_keypoints,true);
  assert.equal(state.monitor.cameraId,null);assert.equal(state.monitor.status,'STOPPED');
  assert.equal(cameraSlots(state.cameras).some(c=>c.configured),false);assert.equal(cameraSlots(state.cameras).every(c=>c.configured),false);
  assert.equal(normalizeMonitor({status:'STOPPED',camera_id:null,session_id:null,frame_seq:0,error:null}).cameraId,null);
});
