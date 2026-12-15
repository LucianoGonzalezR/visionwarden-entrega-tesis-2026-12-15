import {useEffect,useState} from 'react';
import {request} from '../services/api.js';
import MailSenderSettings from './MailSenderSettings.jsx';
import './mail-sender.css';

export default function InitialSetup({live,onDone}) {
  const [busy,setBusy]=useState(false),[mailBusy,setMailBusy]=useState(false),[error,setError]=useState('');
  async function finish(skipEmail) {
    setBusy(true);setError('');
    try {await request('/api/setup/complete',{method:'POST',body:{skip_email:skipEmail}});onDone();}
    catch {setError('No se pudo completar la configuración. Intentá nuevamente.');}
    finally {setBusy(false);}
  }
  useEffect(()=>{const previous=document.title;document.title='VisionWarden · Configuración de correo';return()=>{document.title=previous;};},[]);
  return <main className="initial-setup"><div className="setup-content">
    <header className="setup-heading"><img src="/visionwarden-mark.svg" alt=""/><div><p>VisionWarden</p><h1>Conectá el correo de las alertas</h1></div></header>
    <p className="setup-description">Vinculá la cuenta remitente con Google para autorizar el envío. La dirección destinataria se configura por separado en Detection Settings.</p>
    <p className="setup-description">Antes de vincular la cuenta, consultá la <a href="https://lucianogonzalezr.github.io/privacidad.html" target="_blank" rel="noopener noreferrer">política de privacidad de VisionWarden</a>.</p>
    <MailSenderSettings live={live} onSaved={()=>finish(false)} onBusyChange={setMailBusy} setupBusy={busy} initial/>
    <div className="setup-footer"><button type="button" className="secondary-button" disabled={busy||mailBusy||!live.online||live.busy} onClick={()=>finish(true)}>{busy?'Guardando…':'Continuar sin correo'}</button><p>Podés continuar sin vincular una cuenta. La detección y los avisos en pantalla seguirán disponibles.</p></div>
    {error&&<p role="alert">{error}</p>}
  </div></main>;
}
