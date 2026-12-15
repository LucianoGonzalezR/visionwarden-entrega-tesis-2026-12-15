import {useEffect,useRef,useState} from 'react';
import {RotateCcw,TriangleAlert,LoaderCircle,Check,ShieldCheck} from 'lucide-react';

export default function OperationalReset({live}) {
  const [open,setOpen]=useState(false),[accepted,setAccepted]=useState(false);
  const dialog=useRef();
  const state=live.maintenance,result=state.result;
  const pending=state.phase==='pending',checking=state.phase==='checking';
  const canRequest=!result||result.retryRequired||!state.locked;
  useEffect(()=>{if(open&&!dialog.current.open)dialog.current.showModal();if(!open&&dialog.current.open)dialog.current.close();},[open]);
  function begin(){setAccepted(false);setOpen(true);}
  function cancel(){if(!pending){setAccepted(false);setOpen(false);}}
  async function confirm(){if(!accepted||pending)return;await live.resetOperations(true);setOpen(false);setAccepted(false);}
  return <section className="panel operational-settings" aria-labelledby="operational-settings-title">
    <div className="operational-heading"><span><RotateCcw size={22}/></span><div><h3 id="operational-settings-title">Datos operativos</h3><p>Restablecer la configuración y los datos de uso de VisionWarden.</p></div></div>
    <p className="operational-description">Esta acción elimina los datos operativos y deja la aplicación sin cámaras. Es independiente de Limpiar vista, que solo oculta los avisos anteriores.</p>
    {pending&&<p className="reset-notice" role="status"><LoaderCircle size={18} className="spin"/>Restablecimiento en curso. Se están cerrando video, monitoreo y conexiones. No cierres la aplicación; no se puede cancelar desde este botón.</p>}
    {result&&<div className={`reset-result reset-${result.kind}`} role="status"><strong>{result.kind==='success'?<Check size={18}/>:<TriangleAlert size={18}/>} {result.message}</strong>
      {(result.kind==='partial'||result.kind==='busy')&&<ul className="reset-categories">{result.categories.map(category=><li key={category.key}><div><span>{category.label}</span><small>{category.message}{category.pendingCount!==null&&category.pendingCount>0?` Pendientes: ${category.pendingCount}.`:''}</small></div><span className={category.ok?'category-ok':'category-pending'}>{category.ok?'Completado':category.evaluated?'Pendiente':'Sin confirmar'}</span></li>)}</ul>}
      {result.kind!=='success'&&<p>Cancelar la espera, perder conexión o agotar el tiempo no revierte lo que el servidor ya haya hecho. No se enviará otra operación automáticamente.</p>}
    </div>}
    {state.checkMessage&&<p className="reset-notice" role="status">{state.checkMessage}</p>}
    <div className="operational-actions"><button type="button" className="reset-danger-button" disabled={live.mutating||pending||checking||!canRequest} onClick={begin}><RotateCcw size={16}/>{result?.retryRequired?'Reintentar restablecimiento':'Restablecer datos operativos'}</button>
      {result&&result.kind!=='success'&&<button type="button" className="secondary-button" disabled={pending||checking||live.mutating} onClick={()=>live.checkResetState()}>{checking?'Comprobando…':'Comprobar estado del backend'}</button>}
    </div>
    <dialog ref={dialog} className="operational-reset-dialog" aria-labelledby="reset-dialog-title" onCancel={e=>{e.preventDefault();cancel();}}>
      <div className="reset-dialog-heading"><TriangleAlert size={28}/><div><h2 id="reset-dialog-title">Restablecer datos operativos</h2><p>Esta acción no tiene restauración desde este botón.</p></div></div>
      <p>Se eliminarán:</p><ul><li>Cámaras, eventos y destinatario de correo.</li><li>Preferencias personales y credenciales RTSP de VisionWarden guardadas en Windows.</li><li>Logs operativos y respaldos operativos administrados.</li></ul>
      <p>Se detendrán video y monitoreo. La aplicación quedará sin cámaras y tendrás que configurarla nuevamente.</p>
      <div className="reset-preserved"><ShieldCheck size={19}/><p>Se conservan el programa, los modelos y los archivos de investigación y desarrollo. No se eliminan correos ya recibidos ni se promete borrado forense del disco o de copias externas.</p></div>
      <label className="reset-confirmation"><input type="checkbox" checked={accepted} disabled={pending} onChange={e=>setAccepted(e.target.checked)}/>Entiendo el alcance y quiero restablecer los datos operativos.</label>
      {pending&&<p className="reset-notice" role="status"><LoaderCircle size={18} className="spin"/>Operación en curso. La respuesta puede demorar hasta dos minutos.</p>}
      <footer><button type="button" className="secondary-button" disabled={pending} onClick={cancel}>Cancelar</button><button type="button" className="reset-danger-button" disabled={!accepted||pending||live.mutating} onClick={confirm}>{pending?'Restableciendo…':'Confirmar restablecimiento'}</button></footer>
    </dialog>
  </section>;
}
