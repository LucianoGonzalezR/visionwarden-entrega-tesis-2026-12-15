import {useEffect,useId,useRef,useState} from 'react';
import {Video,Save,Eye,EyeOff,ShieldCheck,PlugZap,LoaderCircle} from 'lucide-react';
import {getCamera} from '../services/api.js';
import {getCameraCapabilities,testCameraConnection} from '../services/cameraConnection.js';
import {emptyConnection,draftFromConnection,buildConnection,connectionPreview,switchConnectionMode,cameraPayload} from '../data/rtspConnection.js';
import {cameraChangesLocked,cameraChangeNeedsStop} from '../data/multicamera.js';

export default function CameraConnectionEditor({camera,live,run,onClose}) {
  const [metadata,setMetadata]=useState({name:camera?.name||'',location:camera?.location||'',position:camera?.position||live.cameras.find(c=>!c.configured)?.position||1,enabled:camera?.enabled??!cameraChangesLocked(live.monitor)});
  const [connection,setConnection]=useState(emptyConnection);
  const [saved,setSaved]=useState(null),[editingConnection,setEditingConnection]=useState(!camera);
  const [loading,setLoading]=useState(true),[loadFailed,setLoadFailed]=useState(false),[showPassword,setShowPassword]=useState(false);
  const [capabilities,setCapabilities]=useState({create:false,update:false,savedTest:false,draftTest:false});
  const [error,setError]=useState(''),[testResult,setTestResult]=useState(null),[testing,setTesting]=useState(false);
  const passwordId=useId(),testController=useRef(),mounted=useRef(false);
  useEffect(()=>{
    mounted.current=true;
    const controller=new AbortController();
    async function load(){
      try {
        const [available,row]=await Promise.all([getCameraCapabilities(controller.signal),camera?getCamera(camera.id,controller.signal):Promise.resolve(null)]);
        if(controller.signal.aborted)return;
        setCapabilities(available);setSaved(row?.connection||null);setConnection(draftFromConnection(row?.connection));
      } catch {if(!controller.signal.aborted){setLoadFailed(true);setError("No se pudieron cargar los datos de la cámara. Cerrá el editor y volvé a intentarlo.");}}
      finally {if(!controller.signal.aborted)setLoading(false);}
    }
    load();
    return()=>{mounted.current=false;controller.abort();testController.current?.abort();};
  },[camera?.id]);

  const locked=loading||live.busy||testing;
  const stopRequired=cameraChangesLocked(live.monitor);
  const supportsWrite=camera?capabilities.update:capabilities.create;
  const usesDraft=editingConnection;
  const canTest=usesDraft?capabilities.draftTest:capabilities.savedTest;
  const preview=connectionPreview(connection);
  const invalidate=()=>{testController.current?.abort();setTesting(false);setTestResult(null);setError('');};
  function update(key,value){invalidate();setConnection(previous=>({...previous,[key]:value}));}
  function switchMode(mode){
    try {const next=switchConnectionMode(connection,mode);invalidate();setConnection(next);}
    catch(e){setError(e.message);}
  }
  function toggleConnection(){
    invalidate();setEditingConnection(value=>!value);setShowPassword(false);
    setConnection(draftFromConnection(saved));
  }
  async function test(){
    setError('');setTestResult(null);
    let payload;
    try {payload=usesDraft?buildConnection(connection,!!saved?.password_configured):undefined;}
    catch(e){setError(e.message);return;}
    if(!canTest)return;
    const controller=new AbortController();testController.current=controller;setTesting(true);
    try {
      const result=await testCameraConnection({id:camera?.id,connection:payload},controller.signal);
      if(!controller.signal.aborted&&mounted.current)setTestResult(result);
    } catch(e){if(!controller.signal.aborted&&mounted.current)setError(e.message);}
    finally {if(!controller.signal.aborted&&mounted.current)setTesting(false);}
  }
  async function save(e){
    e.preventDefault();setError('');
    if(!metadata.name.trim()){setError("Ingresá un nombre para la cámara.");return;}
    if(loading||loadFailed||locked||!live.online)return;
    let payload;
    try {payload=cameraPayload(metadata,connection,editingConnection,!!saved?.password_configured);}
    catch(e){setError(e.message);return;}
    if(cameraChangeNeedsStop(live.monitor,camera,payload,camera?'update':'create')){setError("Detené la IA global antes de cambiar la conexión o habilitación de esta cámara.");return;}
    if(camera&&payload.enabled===camera.enabled)delete payload.enabled;
    if(editingConnection){
      if(!supportsWrite){setError("Todavía no se puede guardar una nueva conexión. La conexión existente se conserva.");return;}
    }
    // Metadata-only PATCH omits connection: never replace legacy credentials or resend a source URL.
    if(await run(()=>camera?live.update(camera.id,payload):live.create(payload)))onClose();
  }

  return <form className="panel camera-config camera-editor" onSubmit={save} noValidate>
    <header className="camera-editor-heading"><span className="settings-camera-icon"><Video size={22}/></span><div><h3>{camera?"Editar cámara":"Nueva cámara"}</h3><p>Poné un nombre a la cámara y elegí dónde aparece.</p></div></header>
    <fieldset className="camera-editor-fields" disabled={locked}>
      <div className="camera-config-fields">
        <label>Nombre de la cámara<input required maxLength={100} value={metadata.name} placeholder="p. ej., Cámara de la entrada" onChange={e=>setMetadata(p=>({...p,name:e.target.value}))}/></label>
        <label>Ubicación<input maxLength={100} value={metadata.location} placeholder="p. ej., Living" onChange={e=>setMetadata(p=>({...p,location:e.target.value}))}/></label>
        <label>Posición en la grilla<select value={metadata.position} onChange={e=>setMetadata(p=>({...p,position:Number(e.target.value)}))}>{[1,2,3,4].map(pos=><option key={pos} value={pos} disabled={live.cameras.some(c=>c.configured&&c.position===pos&&c.id!==camera?.id)}>Posición {pos}</option>)}</select></label>
        <label className="camera-enabled-field"><span><strong>Cámara habilitada</strong><small>{stopRequired?"Detené la IA global antes de cambiar la habilitación.":"Incluí esta cámara en el monitoreo."}</small></span><input className="switch" type="checkbox" disabled={stopRequired} checked={metadata.enabled} onChange={e=>setMetadata(p=>({...p,enabled:e.target.checked}))}/></label>
      </div>
      <section className="rtsp-config" aria-label="Conexión de la cámara">
        <div className="rtsp-heading"><div><h4>Conexión de la cámara</h4><p>Conectá una cámara IP mediante RTSP.</p></div>{camera&&<button type="button" className="secondary-button" disabled={stopRequired&&!editingConnection} onClick={toggleConnection}>{editingConnection?"Conservar conexión guardada":"Cambiar conexión"}</button>}</div>
        {stopRequired&&<p className="rtsp-notice">La IA global está activa o deteniéndose. Podés editar nombres, ubicaciones y posiciones. Para cambiar conexiones o habilitar cámaras, detené la IA. Las nuevas cámaras pueden guardarse deshabilitadas.</p>}
        {loading?<p className="rtsp-notice" role="status">Cargando datos de conexión…</p>:camera&&!editingConnection?<div className="rtsp-saved"><ShieldCheck size={22}/><div><strong>{saved?"Conexión RTSP guardada":"Conexión anterior"}</strong><p>{saved?`${saved.host} · Puerto ${saved.port}`:"Esta cámara usa una conexión existente. Podés editar su nombre, ubicación y posición sin cambiarla."}</p><small>{saved?(saved.password_configured?"Hay una contraseña configurada y permanece oculta.":"No hay una contraseña guardada."):"Los datos de conexión se administran en el servicio local y no se muestran acá."}</small></div></div>:<>
          <div className="rtsp-mode" role="group" aria-label="Modo de configuración de la conexión"><button type="button" aria-pressed={connection.mode==='quick'} onClick={()=>switchMode('quick')}>Rápida</button><button type="button" aria-pressed={connection.mode==='advanced'} onClick={()=>switchMode('advanced')}>Avanzada</button></div>
          <div className="rtsp-fields">
            {connection.mode==='quick'?<><label>Dirección IP / Servidor<input autoComplete="off" spellCheck={false} value={connection.host} onChange={e=>update('host',e.target.value)} placeholder="192.168.1.100 o camara.local"/></label><label className="rtsp-port">Puerto RTSP<input inputMode="numeric" autoComplete="off" value={connection.port} onChange={e=>update('port',e.target.value)} placeholder="554"/></label></>:<label className="rtsp-url">URL RTSP · sin credenciales<input autoComplete="off" spellCheck={false} value={connection.url} onChange={e=>update('url',e.target.value)} placeholder="rtsp://camera.local:554/stream?channel=1"/><small>Ingresá el usuario y la contraseña en los campos separados de abajo.</small></label>}
            <label>Usuario<input autoComplete="off" spellCheck={false} value={connection.username} onChange={e=>update('username',e.target.value)} placeholder="Usuario de la cámara"/></label>
            <label>Contraseña<div className="camera-address-control"><input id={passwordId} type={showPassword?'text':'password'} autoComplete="new-password" value={connection.password} onChange={e=>update('password',e.target.value)} placeholder={saved?.password_configured?"Dejá vacío para conservar la contraseña guardada":"Contraseña de la cámara"}/><button type="button" className="address-visibility-button" aria-controls={passwordId} aria-pressed={showPassword} aria-label={showPassword?"Ocultar contraseña":"Mostrar contraseña"} onClick={()=>setShowPassword(value=>!value)}>{showPassword?<EyeOff size={17}/>:<Eye size={17}/>}<span>{showPassword?"Ocultar":"Mostrar"}</span></button></div>{saved?.password_configured&&<small>Contraseña configurada. Ingresá una nueva solo si querés reemplazarla.</small>}</label>
          </div>
          {connection.mode==='quick'&&<p className="rtsp-helper">La configuración rápida usa /Streaming/Channels/101, una ruta habitual para esta cámara. Si necesitás otra ruta o parámetros de URL, elegí Avanzada.</p>}
          <div className="rtsp-preview"><span>Vista previa de la conexión · contraseña oculta</span><code>{preview||"Completá los datos de conexión para ver una vista previa."}</code></div>
          <p className="rtsp-helper">La contraseña guardada no se muestra. Las credenciales se envían por separado al servicio local y se guardan de forma segura en Windows.</p>
          {!supportsWrite&&<p className="rtsp-notice">La conexión está preparada. Podrás guardarla cuando el servicio local admita esta función.</p>}
        </>}
        <div className="rtsp-test"><button type="button" className="secondary-button" disabled={locked||loadFailed||!live.online||!canTest} onClick={test}>{testing?<LoaderCircle size={16} className="spin"/>:<PlugZap size={16}/>} {testing?"Probando…":"Probar conexión"}</button>{!loading&&!canTest&&<span>Esta versión del servicio local todavía no permite probar la conexión.</span>}{testResult&&<span className={testResult.connected?'rtsp-test-success':'rtsp-test-failure'} role="status">{testResult.connected?"Conexión exitosa.":"La conexión falló. Revisá la dirección, el usuario y la contraseña de la cámara."}</span>}</div>
      </section>
    </fieldset>
    {error&&<p role="alert" className="form-error">{error}</p>}
    <footer className="form-actions camera-editor-actions"><button type="button" className="secondary-button" disabled={live.busy} onClick={onClose}>Cancelar</button><button className="primary-button" disabled={locked||loadFailed||!live.online||(editingConnection&&!supportsWrite)}><Save size={16}/>{loading?"Cargando…":live.busy?"Guardando…":"Guardar cámara"}</button></footer>
  </form>;
}
