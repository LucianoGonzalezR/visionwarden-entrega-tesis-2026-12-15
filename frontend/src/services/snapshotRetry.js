import {probeCameraSnapshot} from './api.js';
// Same bounded policy per camera. Terminal 404/409 never auto-retry.
export async function waitForSnapshot(id,{signal,probe=probeCameraSnapshot,wait=(ms,s)=>new Promise((resolve,reject)=>{
  const cancel=()=>{clearTimeout(timer);reject(new DOMException('Aborted','AbortError'));};
  const timer=setTimeout(()=>{s?.removeEventListener('abort',cancel);resolve();},ms);
  s?.addEventListener('abort',cancel,{once:true});if(s?.aborted)cancel();
}),attempts=4}={}) {
  let result={available:false,terminal:false,status:null};
  for(let index=0;index<attempts;index++){
    if(signal?.aborted)throw new DOMException('Aborted','AbortError');
    result=await probe(id,signal);
    if(result.available||result.terminal)return result;
    if(index+1<attempts)await wait(1000*(index+1),signal);
  }
  return result;
}
