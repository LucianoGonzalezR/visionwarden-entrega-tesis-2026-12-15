import test from 'node:test';
import assert from 'node:assert/strict';
import {initialMailSetupRequired,mailHealthNotice,watchMailSenderStatus} from '../src/data/mailHealth.js';
import {publicGoogleMailSender} from '../src/data/googleMailSender.js';

const connected=(changes={})=>({provider:'GMAIL_OAUTH2',configured:true,email:'sender@example.org',status:'CONNECTED',client_configured:true,
  authorization:{in_progress:false,status:'IDLE',error_code:null},...changes});
const publicState=changes=>publicGoogleMailSender(connected(changes));
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function clock() {
  let next=0;
  const pending=new Map(),delays=[];
  return {pending,delays,schedule(fn,ms){const id=next++;pending.set(id,fn);delays.push(ms);return id;},
    unschedule(id){pending.delete(id);},async advance(){const [id,fn]=pending.entries().next().value;pending.delete(id);await fn();}};
}

test('completed Gmail reconnection stays in monitoring, while first run, SMTP upgrade and explicit setup keep their assistant',()=>{
  assert.equal(initialMailSetupRequired(null),false);
  assert.equal(initialMailSetupRequired({required:false,completed:true}),false);
  assert.equal(initialMailSetupRequired({required:true,completed:true,reason:'RECONNECT_REQUIRED'}),false);
  for(const reason of ['INITIAL_SETUP','SMTP_UPGRADE_REQUIRED','MAIL_SETUP_REQUESTED'])
    assert.equal(initialMailSetupRequired({required:true,completed:true,reason}),true);
  assert.equal(initialMailSetupRequired({required:true,completed:false,reason:'RECONNECT_REQUIRED'}),true);
});

test('reauthorization is actionable without making healthy or disabled mail look broken',()=>{
  const lost=mailHealthNotice(publicState({configured:false,status:'RECONNECT_REQUIRED',last_error_code:'RECONNECT_REQUIRED'}));
  assert.equal(lost.title,'Correo requiere reconexión');assert.equal(lost.action,'Reconectar');
  assert.equal(mailHealthNotice(publicState()),null);
  const disabled=publicState({provider:'DISABLED',configured:false,email:null,status:'NOT_CONFIGURED'});
  assert.equal(mailHealthNotice(disabled),null);
  assert.equal(mailHealthNotice(disabled,true,true),null);
});

test('network, quota, ambiguous delivery and Windows failures ask for review, without claiming authorization was revoked',()=>{
  for(const code of ['GOOGLE_TEMPORARILY_UNAVAILABLE','GMAIL_RATE_LIMITED','GMAIL_SEND_UNCONFIRMED','TOKEN_UNAVAILABLE']) {
    const notice=mailHealthNotice(publicState({last_error_code:code}));
    assert.equal(notice.kind,'delivery');assert.equal(notice.action,'Revisar correo');
    assert.notEqual(notice.title,'Correo requiere reconexión');
  }
  const windows=mailHealthNotice(publicState({last_error_code:'TOKEN_UNAVAILABLE'}));
  assert.match(windows.message,/Windows/);assert.doesNotMatch(windows.message,/Volvé a conectar/);
  const uncertain=mailHealthNotice(publicState({last_error_code:'GMAIL_SEND_UNCONFIRMED'}));
  assert.match(uncertain.message,/Revisá si llegó/);
});

test('a missing local OAuth client is shown as configuration trouble, not a healthy connection',()=>{
  const notice=mailHealthNotice(publicState({client_configured:false,configured:false}));
  assert.equal(notice.kind,'configuration');assert.equal(notice.action,'Revisar correo');
});

test('a failed local status read remains unknown and never fabricates a need to reconnect',()=>{
  assert.equal(mailHealthNotice(null,true),null);
  assert.equal(mailHealthNotice(null,true,true).kind,'unknown');
  const notice=mailHealthNotice(publicState(),true);
  assert.equal(notice.kind,'unknown');assert.equal(notice.action,'Revisar correo');
  const known=mailHealthNotice(publicState({configured:false,status:'RECONNECT_REQUIRED'}),true);
  assert.equal(known.kind,'reconnect');
});

test('watcher keeps polling idle mail, detects lost authorization and clears after recovery at 15 second serial intervals',async()=>{
  const timer=clock(),seen=[];
  const values=[connected(),connected({configured:false,status:'RECONNECT_REQUIRED'}),connected()];
  const stop=watchMailSenderStatus({loadStatus:async()=>values.shift(),onStatus:value=>seen.push(mailHealthNotice(value)),
    schedule:timer.schedule,unschedule:timer.unschedule});
  await flush();assert.equal(seen.length,1);assert.equal(seen[0],null);
  await timer.advance();assert.equal(seen[1].kind,'reconnect');
  await timer.advance();assert.equal(seen[2],null);
  assert.deepEqual(timer.delays,[15000,15000,15000]);assert.equal(timer.pending.size,1);
  stop();assert.equal(timer.pending.size,0);
});

test('watcher cannot overlap requests and never schedules while one is pending',async()=>{
  const timer=clock();let resolve,calls=0;
  const stop=watchMailSenderStatus({loadStatus:()=>{calls++;return new Promise(done=>{resolve=done;});},onStatus:()=>{},
    schedule:timer.schedule,unschedule:timer.unschedule});
  await flush();assert.equal(calls,1);assert.equal(timer.pending.size,0);
  resolve(connected());await flush();assert.equal(timer.pending.size,1);assert.equal(calls,1);
  stop();
});

test('temporary metadata failures preserve last observed state and recover without callbacks that mutate credentials',async()=>{
  const timer=clock(),states=[],errors=[];let count=0;
  const stop=watchMailSenderStatus({loadStatus:async()=>{if(++count===2)throw Error('private transport details');return connected();},
    onStatus:value=>states.push(value),onError:(...args)=>errors.push(args),schedule:timer.schedule,unschedule:timer.unschedule});
  await flush();await timer.advance();
  assert.equal(states.length,1);assert.equal(states[0].status,'CONNECTED');assert.deepEqual(errors,[[]]);
  await timer.advance();assert.equal(states.length,2);assert.equal(states[1].status,'CONNECTED');
  stop();
});

test('unavailable mail API on an older backend stops quietly and never invents a disabled account',async()=>{
  const timer=clock(),states=[],errors=[];let unavailable=0;
  watchMailSenderStatus({loadStatus:async()=>{throw Object.assign(Error('old backend'),{status:404});},
    onStatus:value=>states.push(value),onError:()=>errors.push(true),onUnavailable:()=>unavailable++,schedule:timer.schedule,unschedule:timer.unschedule});
  await flush();assert.equal(unavailable,1);assert.deepEqual(states,[]);assert.deepEqual(errors,[]);assert.equal(timer.pending.size,0);
});

test('malformed status is reported as unknown and is retried without leaking untrusted fields',async()=>{
  const timer=clock(),states=[],errors=[];let calls=0;
  const stop=watchMailSenderStatus({loadStatus:async()=>++calls===1?{refresh_token:'private-token'}:connected(),
    onStatus:value=>states.push(value),onError:(...args)=>errors.push(args),schedule:timer.schedule,unschedule:timer.unschedule});
  await flush();assert.deepEqual(states,[]);assert.deepEqual(errors,[[]]);assert.equal(timer.pending.size,1);
  await timer.advance();assert.equal(states.length,1);assert.equal(JSON.stringify(states).includes('private-token'),false);
  stop();
});

test('parent abort cancels an in-flight request and ignores a late response after maintenance, reset or unmount',async()=>{
  const parent=new AbortController(),timer=clock(),states=[];let resolve,observedSignal;
  watchMailSenderStatus({loadStatus:signal=>{observedSignal=signal;return new Promise(done=>{resolve=done;});},
    onStatus:value=>states.push(value),signal:parent.signal,schedule:timer.schedule,unschedule:timer.unschedule});
  parent.abort();assert.equal(observedSignal.aborted,true);
  resolve(connected({configured:false,status:'RECONNECT_REQUIRED'}));await flush();
  assert.deepEqual(states,[]);assert.equal(timer.pending.size,0);
});

test('already aborted sessions do not perform even the first metadata read',async()=>{
  const parent=new AbortController();parent.abort();let calls=0;
  const stop=watchMailSenderStatus({loadStatus:async()=>{calls++;return connected();},onStatus:()=>{},signal:parent.signal});
  await flush();assert.equal(calls,0);stop();
});
