import test from 'node:test';
import assert from 'node:assert/strict';
import {googleAuthorizationNotice,googleSenderReady,pollGoogleAuthorization,publicGoogleMailSender} from '../src/data/googleMailSender.js';

const status=(changes={})=>({provider:'GMAIL_OAUTH2',configured:false,email:null,status:'NOT_CONFIGURED',client_configured:true,
  authorization:{in_progress:false,status:'IDLE',error_code:null},...changes});
const connected=()=>status({configured:true,email:'sender@example.org',status:'CONNECTED',
  authorization:{in_progress:false,status:'COMPLETE',error_code:null}});
const waiting=()=>status({authorization:{in_progress:true,status:'WAITING',error_code:null}});
const flush=()=>new Promise(resolve=>setImmediate(resolve));
function clock() {
  let next=0;
  const pending=new Map(),delays=[];
  return {pending,delays,schedule(fn,ms){const id=next++;pending.set(id,fn);delays.push(ms);return id;},
    unschedule(id){pending.delete(id);},async advance(){const [id,fn]=pending.entries().next().value;pending.delete(id);await fn();}};
}

test('public sender state whitelists metadata and excludes tokens, callback URLs and vault references',()=>{
  const sender=publicGoogleMailSender({...connected(),access_token:'private-access-token',refresh_token:'private-refresh-token',
    credential_ref:'private-vault-ref',authorization_url:'private-url',authorization:{in_progress:false,status:'COMPLETE',
      error_code:null,state:'private-state',code:'private-code'}});
  assert.equal(sender.email,'sender@example.org');
  assert.equal(googleSenderReady(sender),true);
  assert.equal(JSON.stringify(sender).includes('private-'),false);
  assert.deepEqual(Object.keys(sender),['provider','configured','email','status','clientConfigured','legacySenderAvailable','lastErrorCode','authorization']);
});

test('SMTP migration and expired Google authorization cannot finish the Google setup',()=>{
  const smtp=publicGoogleMailSender(status({provider:'SMTP',configured:true,email:'previous@example.org',
    legacy_sender_available:true}));
  assert.equal(smtp.configured,true);assert.equal(smtp.legacySenderAvailable,true);
  assert.equal(googleSenderReady(smtp),false);
  const expired=publicGoogleMailSender(status({configured:true,email:'sender@example.org',status:'RECONNECT_REQUIRED'}));
  assert.equal(googleSenderReady(expired),false);
  assert.match(googleAuthorizationNotice(expired),/necesita renovarse/);
});

test('delivery errors remain visible without exposing unrecognized provider responses',()=>{
  const disabled=publicGoogleMailSender({...connected(),last_error_code:'GMAIL_API_NOT_ENABLED'});
  assert.match(googleAuthorizationNotice(disabled),/configuración en Google/);
  const limited=publicGoogleMailSender({...connected(),last_error_code:'GMAIL_RATE_LIMITED'});
  assert.match(googleAuthorizationNotice(limited),/limitó temporalmente/);
  const unknown=publicGoogleMailSender({...connected(),last_error_code:'private-provider-response'});
  assert.equal(unknown.lastErrorCode,null);
  assert.equal(JSON.stringify(unknown).includes('private-provider'),false);
});

test('malformed sender contracts and unconfirmed email cannot enable continuation',()=>{
  assert.throws(()=>publicGoogleMailSender(status({configured:'yes'})));
  assert.throws(()=>publicGoogleMailSender(status({client_configured:undefined})));
  assert.throws(()=>publicGoogleMailSender({...connected(),email:'invalid\naddress@example.org'}));
  assert.throws(()=>publicGoogleMailSender(status({authorization:{in_progress:'yes'}})));
});

test('missing client and denied permission produce clear messages without provider exception text',()=>{
  assert.match(googleAuthorizationNotice(publicGoogleMailSender(status({client_configured:false}))),/todavía no está configurada/);
  const denied=publicGoogleMailSender(status({authorization:{in_progress:false,status:'ERROR',error_code:'ACCESS_DENIED',
    description:'private-provider-exception'}}));
  assert.match(googleAuthorizationNotice(denied),/No se autorizó/);
  const unknown=publicGoogleMailSender(status({authorization:{in_progress:false,status:'ERROR',error_code:'private-provider-exception'}}));
  assert.match(googleAuthorizationNotice(unknown),/No se pudo conectar/);
  assert.equal(googleAuthorizationNotice(unknown).includes('private-provider'),false);
});

test('the backend authorization and reconnect error codes have actionable notices',()=>{
  for(const [code,expected] of [['AUTHORIZATION_TIMEOUT',/tiempo/],['AUTHORIZATION_CANCELLED',/cancelada/],
    ['GOOGLE_PERMISSION_MISSING',/permiso/],['IDENTITY_NOT_VERIFIED',/dirección/],
    ['REFRESH_TOKEN_MISSING',/envío automático/],['TOKEN_UNAVAILABLE',/autorización guardada/],
    ['CLIENT_CONFIG_INVALID',/configurada/],['GMAIL_SEND_UNCONFIRMED',/Revisá si llegó/]]) {
    const sender=publicGoogleMailSender(status({authorization:{in_progress:false,status:'ERROR',error_code:code}}));
    assert.match(googleAuthorizationNotice(sender),expected);
  }
});

test('polling is serial, continues while pending and stops on confirmed completion',async()=>{
  const timer=clock(),seen=[],signals=[];
  let count=0;
  const stop=pollGoogleAuthorization({loadStatus:async signal=>{signals.push(signal);return ++count===1?waiting():connected();},
    onStatus:value=>seen.push(value),schedule:timer.schedule,unschedule:timer.unschedule});
  await flush();
  assert.equal(count,1);assert.equal(timer.pending.size,1);assert.deepEqual(timer.delays,[1000]);
  await timer.advance();
  assert.equal(count,2);assert.equal(seen.length,2);assert.equal(googleSenderReady(seen[1]),true);
  assert.equal(timer.pending.size,0);assert.equal(signals[0].aborted,true);
  stop();assert.equal(timer.pending.size,0);
});

test('cancelled polling aborts its request and ignores a late authorization response',async()=>{
  let resolve,requestSignal;
  const timer=clock(),seen=[],errors=[];
  const stop=pollGoogleAuthorization({loadStatus:signal=>{requestSignal=signal;return new Promise(done=>{resolve=done;});},
    onStatus:value=>seen.push(value),onError:error=>errors.push(error),schedule:timer.schedule,unschedule:timer.unschedule});
  stop();
  assert.equal(requestSignal.aborted,true);
  resolve(connected());await flush();
  assert.deepEqual(seen,[]);assert.deepEqual(errors,[]);assert.equal(timer.pending.size,0);
});

test('polling retries a temporary transport failure and does not overlap requests',async()=>{
  const timer=clock(),seen=[],errors=[];
  let count=0;
  pollGoogleAuthorization({loadStatus:async()=>{if(++count===1)throw Error('network unavailable');return connected();},
    onStatus:value=>seen.push(value),onError:error=>errors.push(error),schedule:timer.schedule,unschedule:timer.unschedule});
  await flush();assert.equal(count,1);assert.equal(errors.length,1);assert.equal(timer.pending.size,1);
  await timer.advance();assert.equal(count,2);assert.equal(seen.length,1);assert.equal(timer.pending.size,0);
});

test('an already aborted parent signal prevents the first request',async()=>{
  const parent=new AbortController();parent.abort();
  let requested=false;
  pollGoogleAuthorization({signal:parent.signal,loadStatus:async()=>{requested=true;return waiting();},onStatus:()=>assert.fail()});
  await flush();assert.equal(requested,false);
});

test('aborting the parent clears an existing polling timer including handle zero',async()=>{
  const parent=new AbortController(),timer=clock();
  let count=0;
  pollGoogleAuthorization({signal:parent.signal,loadStatus:async()=>{count++;return waiting();},onStatus:()=>{},
    schedule:timer.schedule,unschedule:timer.unschedule});
  await flush();assert.equal(timer.pending.size,1);assert.equal(timer.pending.has(0),true);
  parent.abort();assert.equal(timer.pending.size,0);assert.equal(count,1);
});

test('a terminal cancellation stops polling without claiming a connected account',async()=>{
  const timer=clock(),seen=[];
  pollGoogleAuthorization({loadStatus:async()=>status({authorization:{in_progress:false,status:'CANCELLED',error_code:'AUTH_CANCELLED'}}),
    onStatus:value=>seen.push(value),schedule:timer.schedule,unschedule:timer.unschedule});
  await flush();assert.equal(timer.pending.size,0);assert.equal(googleSenderReady(seen[0]),false);
  assert.match(googleAuthorizationNotice(seen[0]),/cancelada/);
});
