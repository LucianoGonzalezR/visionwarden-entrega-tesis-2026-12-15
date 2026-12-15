import {useEffect,useRef,useState} from 'react';
import {request} from '../services/api.js';
import {googleAuthorizationNotice,googleSenderReady,pollGoogleAuthorization,publicGoogleMailSender} from '../data/googleMailSender.js';
import './mail-sender.css';

export default function MailSenderSettings({live,onSaved,onBusyChange,setupBusy=false,initial=false}) {
  const [sender,setSender]=useState(null),[action,setAction]=useState(null),[waiting,setWaiting]=useState(false);
  const [notice,setNotice]=useState(''),[loading,setLoading]=useState(true),[retry,setRetry]=useState(0);
  const mounted=useRef(false),actions=useRef(new Set());
  const maintenance=Boolean(live.maintenance?.locked);
  const authorizing=Boolean(live.online&&!maintenance&&(waiting||sender?.authorization.inProgress));
  const busy=Boolean(action||authorizing);
  const locked=loading||busy||setupBusy||live.busy||!live.online||maintenance;
  const ready=googleSenderReady(sender);

  useEffect(()=>{
    mounted.current=true;
    return()=>{mounted.current=false;actions.current.forEach(controller=>controller.abort());actions.current.clear();};
  },[]);
  useEffect(()=>{onBusyChange?.(busy);},[busy,onBusyChange]);
  useEffect(()=>{
    const controller=new AbortController();
    if(!live.online||maintenance){setSender(null);setLoading(false);setWaiting(false);return()=>controller.abort();}
    setLoading(true);setNotice('');
    request('/api/mail/sender',{signal:controller.signal})
      .then(publicGoogleMailSender)
      .then(value=>{if(!controller.signal.aborted){setSender(value);setWaiting(value.authorization.inProgress);}})
      .catch(()=>{if(!controller.signal.aborted)setNotice('No se pudo cargar la cuenta remitente. Intentá nuevamente.');})
      .finally(()=>{if(!controller.signal.aborted)setLoading(false);});
    return()=>controller.abort();
  },[live.online,maintenance,retry]);
  useEffect(()=>{
    if(!authorizing||!live.online||maintenance)return;
    return pollGoogleAuthorization({
      loadStatus:signal=>request('/api/mail/google/status',{signal}),
      onStatus:value=>{setSender(value);setWaiting(value.authorization.inProgress);setNotice('');if(!value.authorization.inProgress)setRetry(count=>count+1);},
      onError:()=>setNotice('No se pudo consultar la conexión. Reintentando; también podés cancelar.'),
    });
  },[authorizing,live.online,maintenance]);

  async function run(name,work) {
    const controller=new AbortController();actions.current.add(controller);
    setAction(name);setNotice('');
    try {await work(controller.signal);}
    catch {if(!controller.signal.aborted&&mounted.current)setNotice('No se pudo completar la acción. Revisá la conexión y volvé a intentarlo.');}
    finally {actions.current.delete(controller);if(mounted.current)setAction(null);}
  }
  async function refresh(signal) {
    const value=publicGoogleMailSender(await request('/api/mail/sender',{signal}));
    if(mounted.current&&!signal.aborted){setSender(value);setWaiting(value.authorization.inProgress);}
    return value;
  }
  function connect() {
    return run('connect',async signal=>{
      try {await request('/api/mail/google/connect',{method:'POST',signal});}
      catch {
        const value=await refresh(signal);
        if(mounted.current&&!signal.aborted&&!value.authorization.inProgress)setNotice(
          !value.clientConfigured||value.authorization.errorCode?googleAuthorizationNotice(value):'No se pudo iniciar la conexión con Google. Volvé a intentarlo.');
        return;
      }
      if(mounted.current&&!signal.aborted)setWaiting(true);
      await refresh(signal);
    });
  }
  function cancel() {
    return run('cancel',async signal=>{
      await request('/api/mail/google/cancel',{method:'POST',signal,timeoutMs:20000});
      await refresh(signal);
    });
  }
  function disconnect() {
    if(!window.confirm('¿Desconectar esta cuenta remitente? La detección y los avisos en pantalla seguirán disponibles.'))return;
    return run('disconnect',async signal=>{
      await request('/api/mail/google',{method:'DELETE',signal,timeoutMs:20000});
      await refresh(signal);
      if(mounted.current&&!signal.aborted)setNotice('Cuenta remitente desconectada.');
    });
  }
  function finish() {
    return run('continue',async signal=>{
      const value=await refresh(signal);
      if(!googleSenderReady(value))throw new Error('No connected sender');
      await onSaved?.();
    });
  }
  function testEmail() {
    return run('test',async signal=>{
      try {await request('/api/notifications/test-email',{method:'POST',signal,timeoutMs:20000});}
      catch {
        const value=await refresh(signal);
        if(mounted.current&&!signal.aborted)setNotice(value.lastErrorCode?googleAuthorizationNotice(value):'No se pudo confirmar el envío. Revisá si el correo llegó antes de volver a enviarlo.');
        return;
      }
      await refresh(signal);
      if(mounted.current&&!signal.aborted)setNotice('Correo de prueba enviado al destinatario guardado.');
    });
  }

  return <section className="panel settings-section mail-sender-section" aria-busy={loading||Boolean(action)}>
    <h3>Cuenta que envía las alertas</h3>
    <p>Conectá la cuenta de Google que enviará los avisos. La dirección que los recibe se configura por separado en Detection Settings y puede ser de cualquier proveedor.</p>
    <p>Google te pedirá permiso para enviar correo y confirmar la dirección remitente. VisionWarden no solicita acceso para leer tu bandeja ni te pide la contraseña.</p>
    {sender&&<>
      {ready&&<div className="mail-account-card"><span className="mail-account-badge">Cuenta vinculada</span><strong>{sender.email}</strong><p>Esta dirección será la remitente de las alertas.</p></div>}
      {sender.status==='RECONNECT_REQUIRED'&&<div className="mail-account-card mail-account-attention"><span className="mail-account-badge">Requiere reconexión</span>{sender.email&&<strong>{sender.email}</strong>}<p>Volvé a autorizar la cuenta para restablecer el envío de alertas.</p></div>}
      {sender.provider==='SMTP'&&sender.configured&&<p className="mail-upgrade-note">La cuenta anterior se conserva hasta que se complete la conexión con Google.</p>}
      <div className="mail-actions">
        {authorizing?<button type="button" className="secondary-button" disabled={Boolean(action)||setupBusy||!live.online||maintenance} onClick={cancel}>{action==='cancel'?'Cancelando…':'Cancelar conexión'}</button>:<>
          <button type="button" className={ready?'secondary-button':'primary-button'} disabled={locked||!sender.clientConfigured} onClick={connect}>{action==='connect'?'Abriendo Google…':ready?'Usar otra cuenta de Google':sender.status==='RECONNECT_REQUIRED'?'Reconectar cuenta de Google':'Conectar cuenta de Google'}</button>
          {ready&&onSaved&&<button type="button" className="primary-button" disabled={locked} onClick={finish}>{action==='continue'?'Guardando…':'Continuar con esta cuenta'}</button>}
          {ready&&<button type="button" className="secondary-button" disabled={locked} onClick={disconnect}>Desconectar cuenta</button>}
          {ready&&live.settings?.notification_email&&<button type="button" className="secondary-button" disabled={locked} onClick={testEmail}>Enviar correo de prueba</button>}
        </>}
      </div>
    </>}
    <p role="status" aria-live="polite" className="mail-sender-notice">{notice||(loading?'Cargando cuenta remitente…':authorizing?'Terminá la autorización en el navegador que se abrió y después volvé a esta ventana.':googleAuthorizationNotice(sender)||(!live.online?'Esperando conexión con el servicio local…':''))}</p>
    {!loading&&!sender&&live.online&&!maintenance&&<button type="button" className="secondary-button" disabled={Boolean(action)||setupBusy} onClick={()=>setRetry(value=>value+1)}>Reintentar</button>}
  </section>;
}
