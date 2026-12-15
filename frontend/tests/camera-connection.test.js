import {mockApiFetch} from './helpers/mockHttp.js';
import test from 'node:test';
import assert from 'node:assert/strict';
import {emptyConnection,quickUrl,parseRtspUrl,buildConnection,connectionPreview,switchConnectionMode,publicCameraDetail,draftFromConnection,cameraPayload} from '../src/data/rtspConnection.js';
import {cameraCapabilities,testCameraConnection} from '../src/services/cameraConnection.js';
import {getCamera,updateCamera,createCamera} from '../src/services/api.js';
if(typeof globalThis.fetch!=='function')globalThis.fetch=()=>{};
const quick={...emptyConnection(),host:'camera.local',username:'viewer',password:'sensitive:@/?'};
const metadata={name:' Camera ',location:' Room ',position:1,enabled:true};
const publicConnection={type:'rtsp',mode:'quick',host:'camera.local',port:554,path:'/Streaming/Channels/101',username:'viewer',password_configured:true};
const respond=body=>({ok:true,status:200,json:async()=>body});

test('quick setup accepts IPv4, host names and IPv6, with configurable ports',()=>{
  for(const host of ['192.168.1.10','camera.local','camera-1','[2001:db8::1]','2001:db8::1'])assert.ok(quickUrl(host,'8554').href.includes(':8554/Streaming/Channels/101'));
  for(const host of ['999.1.1.1','1.2.3','camera/path','user@host','rtsp://host','-bad.local','host:554',''])assert.throws(()=>quickUrl(host,'554'));
  for(const port of ['0','65536','554.5','abc',''])assert.throws(()=>quickUrl('camera.local',port));
});

test('advanced setup preserves custom paths, IPv6, ports and URL parameters',()=>{
  const url='rtsp://[2001:db8::1]:8554/live/custom?channel=2&transport=tcp';
  assert.equal(buildConnection({...quick,mode:'advanced',url}).url,url);
  assert.equal(parseRtspUrl('rtsps://camera.local/live').protocol,'rtsps:');
});

test('URL credentials and invalid protocols are rejected without echoing secrets',()=>{
  for(const url of ['rtsp://user:secret@host/live','rtsp://user@host/live','http://host/live','rtsp://host/live#fragment','rtsp://host:65536/live','rtsp://host/has space'])assert.throws(()=>parseRtspUrl(url),error=>!error.message.includes('secret'));
});

test('payload credentials stay separate and preview never includes the password',()=>{
  const body=cameraPayload(metadata,quick,true);
  assert.equal(body.connection.password,quick.password);
  assert.equal(body.connection.host,'camera.local');
  assert.equal(body.source_url,undefined);
  const preview=connectionPreview(quick);
  assert.ok(preview.includes('viewer:••••@'));assert.ok(!preview.includes(quick.password));
  assert.equal(buildConnection({...quick,mode:'advanced',url:'rtsp://host/custom?x=1'}).url,'rtsp://host/custom?x=1');
});

test('blank passwords preserve saved credentials and metadata updates omit connection',()=>{
  const draft={...quick,password:''};
  assert.equal('password' in buildConnection(draft,true),false);
  assert.throws(()=>buildConnection(draft,false),/contraseña/);
  assert.deepEqual(cameraPayload(metadata,draft,false),{name:'Camera',location:'Room',position:1,enabled:true});
  assert.equal(buildConnection({...draft,username:''},false).username,'');
});

test('mode conversion keeps shared values and refuses lossy conversion',()=>{
  const advanced=switchConnectionMode(quick,'advanced');
  assert.equal(advanced.password,quick.password);assert.equal(advanced.username,quick.username);
  assert.equal(advanced.url,'rtsp://camera.local:554/Streaming/Channels/101');
  assert.equal(switchConnectionMode(advanced,'quick').host,'camera.local');
  for(const url of ['rtsp://host/other','rtsp://host/Streaming/Channels/101?x=1','rtsps://host/Streaming/Channels/101'])assert.throws(()=>switchConnectionMode({...advanced,url},'quick'),/modo Avanzada/);
});

test('detail adapter drops legacy references and every returned password',()=>{
  const legacy=publicCameraDetail({...metadata,id:1,source_url:'env:FALLGUARD_RTSP_URL'});
  assert.equal(legacy.connection,null);assert.ok(!JSON.stringify(legacy).includes('env:'));
  const modern=publicCameraDetail({...metadata,id:1,source_url:'rtsp://user:secret@host',connection:{...publicConnection,password:'secret'}});
  assert.ok(!JSON.stringify(modern).includes('secret'));
  assert.equal(draftFromConnection(modern.connection).password,'');
  assert.equal(publicCameraDetail({connection:{type:'rtsp',mode:'advanced',url:'rtsp://user:secret@host'}}).connection,null);
  const custom=publicCameraDetail({connection:{...publicConnection,path:'/custom?channel=2'}});
  assert.equal(draftFromConnection(custom.connection).mode,'advanced');
});

const connectionSchema={properties:Object.fromEntries(['type','mode','host','port','path','url','username','password'].map(key=>[key,{type:'string'}]))};
const operation={requestBody:{content:{'application/json':{schema:{properties:{connection:{$ref:'#/components/schemas/Connection'}}}}}},responses:{200:{content:{'application/json':{schema:{properties:{connected:{type:'boolean'}}}}}}}};
test('connection writes and tests remain disabled until their schemas are declared',()=>{
  assert.deepEqual(cameraCapabilities({paths:{}}),{create:false,update:false,savedTest:false,draftTest:false});
  const spec={components:{schemas:{Connection:connectionSchema}},paths:{'/api/cameras':{post:operation},'/api/cameras/{camera_id}':{patch:operation},'/api/cameras/{camera_id}/test':{post:operation},'/api/cameras/test-connection':{post:operation}}};
  assert.deepEqual(cameraCapabilities(spec),{create:true,update:true,savedTest:true,draftTest:true});
  assert.equal(cameraCapabilities({paths:{'/api/cameras/{id}/test':{post:{responses:{200:{}}}}}}).savedTest,false);
});

test('connection tests require actual boolean responses; errors never echo backend messages',async t=>{
  const calls=[];const mock=mockApiFetch(t,async(url,options)=>{calls.push({url,body:options.body&&JSON.parse(options.body)});return respond({connected:false,message:'rtsp://user:secret@host'});});
  assert.deepEqual(await testCameraConnection({id:1}),{connected:false});
  assert.equal(calls[0].url,'/api/cameras/1/test');assert.equal(calls[0].body,undefined);
  const connection=buildConnection(quick);
  assert.deepEqual(await testCameraConnection({id:1,connection}),{connected:false});
  assert.deepEqual(calls[1],{url:'/api/cameras/test-connection',body:{camera_id:1,connection}});
  mock.mock.mockImplementation(async()=>respond({success:true}));
  await assert.rejects(testCameraConnection({id:1}),/resultado válido para la prueba de conexión/);
});

test('saved structured connections require backend confirmation, with sanitized results',async t=>{
  const mock=mockApiFetch(t,async()=>respond({...metadata,id:1,connection:{...publicConnection,password:'secret'}}));
  assert.equal((await getCamera(1)).connection.password,undefined);
  const result=await updateCamera(1,cameraPayload(metadata,quick,true));
  assert.equal(result.connection.password,undefined);
  mock.mock.mockImplementation(async()=>respond({...metadata,id:1}));
  await assert.rejects(createCamera(cameraPayload(metadata,quick,true)),/no confirmó/);
});
