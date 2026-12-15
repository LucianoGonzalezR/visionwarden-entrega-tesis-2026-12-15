import {useEffect,useRef,useState} from 'react';
import {request} from '../services/api.js';
import {mailHealthNotice,watchMailSenderStatus} from '../data/mailHealth.js';
import MailSenderSettings from './MailSenderSettings.jsx';
import './mail-sender.css';

export default function MailConnectionNotice({live,urgent=false,knownGoogleSender=false,onCompleted}) {
  const [sender,setSender]=useState(null),[statusError,setStatusError]=useState(false);
  const [compatible,setCompatible]=useState(true),[retry,setRetry]=useState(0);
  const [requested,setRequested]=useState(false),[mailBusy,setMailBusy]=useState(false),[saving,setSaving]=useState(false);
  const dialog=useRef(),opener=useRef(),saveRequest=useRef(null),mounted=useRef(false);
  const maintenance=Boolean(live.maintenance?.locked),available=Boolean(live.online&&!maintenance);
  const notice=mailHealthNotice(sender,statusError,knownGoogleSender),busy=mailBusy||saving;
  useEffect(()=>{mounted.current=true;return()=>{mounted.current=false;saveRequest.current?.abort();};},[]);
  useEffect(()=>{
    setSender(null);setStatusError(false);setCompatible(true);setRequested(false);setMailBusy(false);setSaving(false);
    saveRequest.current?.abort();
  },[live.resetEpoch,live.sessionEpoch]);
  useEffect(()=>{
    if(!available)return;
    setCompatible(true);
    return watchMailSenderStatus({
      loadStatus:signal=>request('/api/mail/sender',{signal}),
      onStatus:value=>{setSender(value);setStatusError(false);},
      onError:()=>setStatusError(true),
      onUnavailable:()=>{setCompatible(false);setStatusError(false);setSender(null);setRequested(false);},
    });
  },[available,live.resetEpoch,live.sessionEpoch,retry]);
  // Suspend only the email dialog for an urgent fall. Its component and any
  // user-initiated OAuth flow remain mounted, so no authorization is discarded.
  useEffect(()=>{
    const node=dialog.current;if(!node)return;
    const show=requested&&available&&!urgent&&compatible;
    if(show&&!node.open)node.showModal();
    else if(!show&&node.open)node.close();
  },[requested,available,urgent,compatible]);
  function close() {
    if(busy)return;
    setRequested(false);setRetry(value=>value+1);
    opener.current?.focus();
  }
  async function complete() {
    const controller=new AbortController();saveRequest.current=controller;setSaving(true);
    try {
      await request('/api/setup/complete',{method:'POST',body:{skip_email:false},signal:controller.signal});
      if(!mounted.current||controller.signal.aborted)return;
      onCompleted?.();setRequested(false);setRetry(value=>value+1);opener.current?.focus();
    } finally {
      if(saveRequest.current===controller)saveRequest.current=null;
      if(mounted.current&&!controller.signal.aborted)setSaving(false);
    }
  }
  return <>
    {available&&compatible&&notice&&<aside className={`mail-health-banner mail-health-${notice.kind}`} role="status" aria-live="polite">
      <div><strong>{notice.title}</strong><p>{notice.message} La detección y el historial siguen disponibles.</p></div>
      <button ref={opener} type="button" className="secondary-button" disabled={urgent||live.busy} onClick={()=>setRequested(true)}>{notice.action}</button>
    </aside>}
    <dialog ref={dialog} className="mail-reconnect-dialog" aria-labelledby="mail-reconnect-title" onCancel={event=>{event.preventDefault();close();}}>
      <header className="mail-reconnect-heading"><div><h2 id="mail-reconnect-title">Revisar el correo de las alertas</h2><p>Esta revisión mantiene el estado actual del monitoreo.</p></div><button type="button" className="secondary-button" disabled={busy} onClick={close} aria-label="Cerrar revisión del correo">Cerrar</button></header>
      {requested&&<><p className="mail-reconnect-privacy">Consultá la <a href="https://lucianogonzalezr.github.io/privacidad.html" target="_blank" rel="noopener noreferrer">política de privacidad de VisionWarden</a>.</p><MailSenderSettings live={live} onSaved={complete} onBusyChange={setMailBusy} setupBusy={saving}/></>}
    </dialog>
  </>;
}
