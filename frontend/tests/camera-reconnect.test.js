import test from 'node:test';
import assert from 'node:assert/strict';
import {createCameraReconnectWatcher} from '../src/services/cameraReconnect.js';
const pending={id:4,enabled:true,streamSupported:true,independentVideo:true,videoAvailable:false};
function timers(){
  const tasks=new Map();let next=0;
  return {setTimer:fn=>{tasks.set(++next,fn);return next;},clearTimer:id=>tasks.delete(id),get count(){return tasks.size;},async tick(){const [id,fn]=tasks.entries().next().value;tasks.delete(id);await fn();}};
}
test('enabling a camera automatically waits for real video availability and stops when ready',async()=>{
  const clock=timers(),updates=[];let calls=0;
  const watcher=createCameraReconnectWatcher({setTimer:clock.setTimer,clearTimer:clock.clearTimer,load:async()=>[{...pending,videoAvailable:++calls===2}],onUpdate:rows=>updates.push(rows)});
  watcher.start(4);await clock.tick();assert.equal(clock.count,1);assert.equal(updates[0][0].videoAvailable,false);
  await clock.tick();assert.equal(clock.count,0);assert.equal(updates[1][0].videoAvailable,true);assert.equal(calls,2);
});
test('disabling/deleting a camera or leaving the app cancels pending requests and ignores stale replies',async()=>{
  const clock=timers(),updates=[];let finish,signal;
  const watcher=createCameraReconnectWatcher({setTimer:clock.setTimer,clearTimer:clock.clearTimer,load:s=>{signal=s;return new Promise(resolve=>{finish=resolve;});},onUpdate:rows=>updates.push(rows)});
  watcher.start(4);const request=clock.tick();watcher.cancel();assert.equal(signal.aborted,true);
  finish([{...pending,videoAvailable:true}]);await request;assert.equal(updates.length,0);assert.equal(clock.count,0);
  watcher.start(4);watcher.dispose();assert.equal(clock.count,0);watcher.start(4);assert.equal(clock.count,0);
});
test('an unavailable camera has bounded retries, and unsupported or disabled cameras stop immediately',async()=>{
  const clock=timers();let calls=0;
  const watcher=createCameraReconnectWatcher({setTimer:clock.setTimer,clearTimer:clock.clearTimer,maxAttempts:3,load:async()=>{calls++;return [pending];},onUpdate:()=>{}});
  watcher.start(4);while(clock.count)await clock.tick();assert.equal(calls,3);
  for(const rows of [[],[{...pending,enabled:false}],[{...pending,streamSupported:false}],[{...pending,independentVideo:false}]]){
    const other=createCameraReconnectWatcher({setTimer:clock.setTimer,clearTimer:clock.clearTimer,load:async()=>rows,onUpdate:()=>{}});
    other.start(4);await clock.tick();assert.equal(clock.count,0);other.dispose();
  }
});
