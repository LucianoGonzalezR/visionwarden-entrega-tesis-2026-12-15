import {ApiError} from './errors.js';
export const API_BASE=(import.meta.env?.VITE_API_BASE_URL||'').replace(/\/$/,'');

function checkHost(base){
  if(!base||typeof window==='undefined')return;
  const url=new URL(base,window.location.href);
  if(url.hostname!==window.location.hostname||url.protocol!==window.location.protocol)throw new ApiError("Usá la misma dirección y el mismo protocolo para la interfaz y el servicio local.",null,'SESSION_HOST_MISMATCH');
}
function waitFor(promise,signal){
  if(signal?.aborted)return Promise.reject(new DOMException('Aborted','AbortError'));
  if(!signal)return promise;
  return new Promise((resolve,reject)=>{
    const abort=()=>reject(new DOMException('Aborted','AbortError'));
    signal.addEventListener('abort',abort,{once:true});
    promise.then(resolve,reject).finally(()=>signal.removeEventListener('abort',abort));
  });
}
export function createSessionClient({baseUrl=API_BASE,fetchImpl=(...args)=>fetch(...args)}={}) {
  // Private capability: never enters React state, browser storage, URLs or logs.
  let token=null,bootstrap=null,version=0,blocked=null;
  const listeners=new Set();
  const publish=()=>listeners.forEach(listener=>listener({ready:!!token,version}));
  function invalidate(expected){
    if(expected!==undefined&&expected!==token)return;
    token=null;version++;blocked=null;publish();
  }
  async function ensure(){
    checkHost(baseUrl);
    if(token)return token;
    if(blocked)throw blocked;
    if(!bootstrap){
      const controller=new AbortController(),started=version;
      const timer=setTimeout(()=>controller.abort(),8000);
      bootstrap=Promise.resolve().then(async()=>{
        try {
          const response=await fetchImpl(`${baseUrl}/api/session`,{method:'POST',headers:{'X-VisionWarden-Bootstrap':'1',Accept:'application/json'},credentials:'include',cache:'no-store',signal:controller.signal});
          if(response.status!==200)throw new ApiError(response.status===403?"La dirección local no está autorizada. Revisá desde dónde abriste la aplicación.":"No se pudo abrir la sesión local.",response.status,'SESSION_BOOTSTRAP_FAILED');
          const body=await response.json();
          if(typeof body?.session_token!=='string'||!body.session_token||body.session_token.length>512)throw new ApiError("La respuesta de la sesión local es inválida.",null,'SESSION_BOOTSTRAP_FAILED');
          if(started!==version)throw new ApiError("La sesión cambió durante la conexión.",null,'SESSION_CHANGED');
          token=body.session_token;version++;publish();return token;
        } catch(error){
          const safe=error instanceof ApiError?error:new ApiError("No se pudo abrir la sesión local. Revisá que el servicio esté en ejecución.",null,'SESSION_BOOTSTRAP_FAILED');
          if(safe.status===403)blocked=safe;
          throw safe;
        } finally {clearTimeout(timer);bootstrap=null;}
      });
    }
    return bootstrap;
  }
  async function authorizedFetch(path,options={}){
    if(options.signal?.aborted)throw new DOMException('Aborted','AbortError');
    for(let attempt=0;attempt<2;attempt++){
      const current=await waitFor(ensure(),options.signal);
      if(options.signal?.aborted)throw new DOMException('Aborted','AbortError');
      const response=await fetchImpl(`${baseUrl}${path}`,{...options,credentials:'include',headers:{...options.headers,'X-VisionWarden-Session':current}});
      if(response.status!==401)return response;
      await response.body?.cancel?.();
      if(attempt===1){invalidate(current);blocked=new ApiError("La sesión local fue rechazada. Volvé a abrir la aplicación desde una dirección autorizada.",401,'SESSION_REJECTED');throw blocked;}
      invalidate(current); // Another simultaneous 401 may already have renewed it.
    }
  }
  return {
    authorizedFetch,
    prepare:async signal=>{if(signal?.aborted)throw new DOMException('Aborted','AbortError');await waitFor(ensure(),signal);return true;},
    renew:async signal=>{if(signal?.aborted)throw new DOMException('Aborted','AbortError');if(!bootstrap)invalidate();await waitFor(ensure(),signal);return true;},
    invalidate:()=>invalidate(),
    subscribe:listener=>{listeners.add(listener);listener({ready:!!token,version});return()=>listeners.delete(listener);},
  };
}
export const localSession=createSessionClient();
export const prepareSession=signal=>localSession.prepare(signal);
export const renewSession=signal=>localSession.renew(signal);
export const invalidateSession=()=>localSession.invalidate();
export const subscribeSession=listener=>localSession.subscribe(listener);
export const authorizedFetch=(path,options)=>localSession.authorizedFetch(path,options);
export function createWsPolicyBudget(){let used=false;return {take(){if(used)return false;used=true;return true;},healthy(){used=false;}};}
