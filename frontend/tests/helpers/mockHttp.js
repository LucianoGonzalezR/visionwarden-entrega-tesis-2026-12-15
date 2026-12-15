import {invalidateSession} from '../../src/services/session.js';
if(typeof globalThis.fetch!=='function')globalThis.fetch=()=>{};
export function mockApiFetch(t,handler){
  invalidateSession();
  return t.mock.method(globalThis,'fetch',async(url,options)=>url.endsWith('/api/session')?{ok:true,status:200,json:async()=>({session_token:'mock-session-for-unit-tests-only'})}:handler(url,options));
}
