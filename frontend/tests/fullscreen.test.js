import test from 'node:test';
import assert from 'node:assert/strict';
import {fullscreenState,setFullscreen,toggleFullscreen} from '../src/services/fullscreen.js';

test('desktop fullscreen calls the native window, never browser fullscreen',async()=>{
  let full=false;
  const win={pywebview:{api:{get_window_state:async()=>({fullscreen:full}),set_fullscreen:async enabled=>({fullscreen:full=enabled})}}};
  const doc={documentElement:{requestFullscreen:()=>{throw Error('Wrong fullscreen API');}}};
  assert.equal(await fullscreenState(win,doc),false);
  assert.equal(await toggleFullscreen(win,doc),true);
  assert.equal(await setFullscreen(false,win,doc),false);
});

test('browser fallback follows the real fullscreen element',async()=>{
  const doc={fullscreenElement:null,exitFullscreen:async()=>{doc.fullscreenElement=null;},documentElement:{requestFullscreen:async()=>{doc.fullscreenElement=doc.documentElement;}}};
  assert.equal(await toggleFullscreen({},doc),true);
  assert.equal(await toggleFullscreen({},doc),false);
});

test('desktop errors are surfaced without claiming fullscreen succeeded',async()=>{
  const win={pywebview:{api:{set_fullscreen:async()=>{throw Error('Window unavailable');}}}};
  await assert.rejects(()=>setFullscreen(true,win,{}));
});
