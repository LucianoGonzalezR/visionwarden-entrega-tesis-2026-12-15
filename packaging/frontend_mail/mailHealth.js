import {googleAuthorizationNotice,publicGoogleMailSender} from './googleMailSender.js';

// This watcher reads local public metadata only. It does not contact Google,
// refresh credentials, send mail, or test whether a future delivery will work.
export function watchMailSenderStatus({loadStatus,onStatus,onError,onUnavailable,signal,
  intervalMs=15000,schedule=setTimeout,unschedule=clearTimeout}) {
  const controller=new AbortController();
  let stopped=false,timer=null;
  function stop() {
    stopped=true;controller.abort();
    if(timer!==null)unschedule(timer);
    timer=null;signal?.removeEventListener('abort',stop);
  }
  async function poll() {
    timer=null;
    if(stopped)return;
    try {
      const value=publicGoogleMailSender(await loadStatus(controller.signal));
      if(stopped)return;
      onStatus(value);
    } catch(error) {
      if(stopped)return;
      if(error?.status===404){onUnavailable?.();stop();return;}
      onError?.();
    }
    if(!stopped)timer=schedule(poll,intervalMs);
  }
  signal?.addEventListener('abort',stop,{once:true});
  if(signal?.aborted)stop();else void poll();
  return stop;
}

export function mailHealthNotice(sender,statusUnavailable=false,knownGoogleSender=false) {
  if(sender?.provider==='GMAIL_OAUTH2') {
    if(sender.status==='RECONNECT_REQUIRED')return {
      kind:'reconnect',title:'Correo requiere reconexión',action:'Reconectar',
      message:'Volvé a autorizar la cuenta remitente para restablecer los avisos por correo.',
    };
    if(!sender.clientConfigured)return {
      kind:'configuration',title:'Correo no disponible',action:'Revisar correo',
      message:'La configuración de conexión con Google necesita revisión.',
    };
    if(sender.lastErrorCode==='TOKEN_UNAVAILABLE')return {
      kind:'delivery',title:'Problema con el envío de correo',action:'Revisar correo',
      message:'Windows no pudo recuperar la autorización guardada. Revisá el acceso a las credenciales de esta instalación.',
    };
    if(sender.lastErrorCode)return {
      kind:'delivery',title:'Problema con el envío de correo',action:'Revisar correo',
      message:googleAuthorizationNotice(sender),
    };
  }
  if(statusUnavailable&&(sender?.provider==='GMAIL_OAUTH2'||(!sender&&knownGoogleSender)))return {
    kind:'unknown',title:'Estado del correo sin confirmar',action:'Revisar correo',
    message:'No se pudo consultar el estado local del correo. Se seguirá comprobando automáticamente.',
  };
  return null;
}

export function initialMailSetupRequired(setup) {
  return Boolean(setup?.required&&!(setup.completed&&setup.reason==='RECONNECT_REQUIRED'));
}
