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
      } catch {if(!controller.signal.aborted){setLoadFailed(true);setError('Camera details could not be loaded. Close this editor and try again.');}}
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
    if(!metadata.name.trim()){setError('Enter a camera name.');return;}
    if(loading||loadFailed||locked||!live.online)return;
    let payload;
    try {payload=cameraPayload(metadata,connection,editingConnection,!!saved?.password_configured);}
    catch(e){setError(e.message);return;}
    if(cameraChangeNeedsStop(live.monitor,camera,payload,camera?'update':'create')){setError('Stop global AI before changing this camera connection or enablement.');return;}
    if(camera&&payload.enabled===camera.enabled)delete payload.enabled;
    if(editingConnection){
      if(!supportsWrite){setError('Saving a new connection is not available yet. Your existing connection has not changed.');return;}
    }
    // Metadata-only PATCH omits connection: never replace legacy credentials or resend a source URL.
    if(await run(()=>camera?live.update(camera.id,payload):live.create(payload)))onClose();
  }

  return <form className="panel camera-config camera-editor" onSubmit={save} noValidate>
    <header className="camera-editor-heading"><span className="settings-camera-icon"><Video size={22}/></span><div><h3>{camera?'Edit camera':'New camera'}</h3><p>Give your camera a name and choose where it appears.</p></div></header>
    <fieldset className="camera-editor-fields" disabled={locked}>
      <div className="camera-config-fields">
        <label>Camera name<input required maxLength={100} value={metadata.name} placeholder="e.g. Entrance camera" onChange={e=>setMetadata(p=>({...p,name:e.target.value}))}/></label>
        <label>Location<input maxLength={100} value={metadata.location} placeholder="e.g. Living room" onChange={e=>setMetadata(p=>({...p,location:e.target.value}))}/></label>
        <label>Grid position<select value={metadata.position} onChange={e=>setMetadata(p=>({...p,position:Number(e.target.value)}))}>{[1,2,3,4].map(pos=><option key={pos} value={pos} disabled={live.cameras.some(c=>c.configured&&c.position===pos&&c.id!==camera?.id)}>Position {pos}</option>)}</select></label>
        <label className="camera-enabled-field"><span><strong>Camera enabled</strong><small>{stopRequired?'Stop global AI before changing enablement.':'Include this camera in your monitoring setup.'}</small></span><input className="switch" type="checkbox" disabled={stopRequired} checked={metadata.enabled} onChange={e=>setMetadata(p=>({...p,enabled:e.target.checked}))}/></label>
      </div>
      <section className="rtsp-config" aria-label="Camera connection">
        <div className="rtsp-heading"><div><h4>Camera connection</h4><p>Connect an IP camera using RTSP.</p></div>{camera&&<button type="button" className="secondary-button" disabled={stopRequired&&!editingConnection} onClick={toggleConnection}>{editingConnection?'Keep saved connection':'Change connection'}</button>}</div>
        {stopRequired&&<p className="rtsp-notice">Global AI is active or stopping. Existing cameras allow name, location and position changes. Stop global AI to change connections or enablement. New cameras can be saved disabled.</p>}
        {loading?<p className="rtsp-notice" role="status">Loading connection details…</p>:camera&&!editingConnection?<div className="rtsp-saved"><ShieldCheck size={22}/><div><strong>{saved?'Saved RTSP connection':'Legacy connection'}</strong><p>{saved?`${saved.host} · Port ${saved.port}`:'This camera uses an existing connection. You can edit its name, location and position without changing it.'}</p><small>{saved?(saved.password_configured?'A password is configured and stays hidden.':'No saved password reported.'):'Connection details are managed by the backend and are not exposed here.'}</small></div></div>:<>
          <div className="rtsp-mode" role="group" aria-label="Connection setup mode"><button type="button" aria-pressed={connection.mode==='quick'} onClick={()=>switchMode('quick')}>Quick Setup</button><button type="button" aria-pressed={connection.mode==='advanced'} onClick={()=>switchMode('advanced')}>Advanced</button></div>
          <div className="rtsp-fields">
            {connection.mode==='quick'?<><label>IP address / Host<input autoComplete="off" spellCheck={false} value={connection.host} onChange={e=>update('host',e.target.value)} placeholder="192.168.1.100 or camera.local"/></label><label className="rtsp-port">RTSP port<input inputMode="numeric" autoComplete="off" value={connection.port} onChange={e=>update('port',e.target.value)} placeholder="554"/></label></>:<label className="rtsp-url">RTSP URL · without credentials<input autoComplete="off" spellCheck={false} value={connection.url} onChange={e=>update('url',e.target.value)} placeholder="rtsp://camera.local:554/stream?channel=1"/><small>Keep username and password in the separate fields below.</small></label>}
            <label>Username<input autoComplete="off" spellCheck={false} value={connection.username} onChange={e=>update('username',e.target.value)} placeholder="Camera username"/></label>
            <label>Password<div className="camera-address-control"><input id={passwordId} type={showPassword?'text':'password'} autoComplete="new-password" value={connection.password} onChange={e=>update('password',e.target.value)} placeholder={saved?.password_configured?'Leave blank to keep the saved password':'Camera password'}/><button type="button" className="address-visibility-button" aria-controls={passwordId} aria-pressed={showPassword} aria-label={showPassword?'Hide password':'Show password'} onClick={()=>setShowPassword(value=>!value)}>{showPassword?<EyeOff size={17}/>:<Eye size={17}/>}<span>{showPassword?'Hide':'Show'}</span></button></div>{saved?.password_configured&&<small>Password configured. Enter a new one only to replace it.</small>}</label>
          </div>
          {connection.mode==='quick'&&<p className="rtsp-helper">Quick Setup uses /Streaming/Channels/101, a frequent path that works with your current camera. For a different path or URL parameters, choose Advanced.</p>}
          <div className="rtsp-preview"><span>Connection preview · password hidden</span><code>{preview||'Complete the connection fields to see a preview.'}</code></div>
          <p className="rtsp-helper">The saved password is never shown here. Credentials are sent separately to the backend for secure storage in Windows.</p>
          {!supportsWrite&&<p className="rtsp-notice">Connection setup is ready here. Saving new connections will become available when the backend supports it.</p>}
        </>}
        <div className="rtsp-test"><button type="button" className="secondary-button" disabled={locked||loadFailed||!live.online||!canTest} onClick={test}>{testing?<LoaderCircle size={16} className="spin"/>:<PlugZap size={16}/>} {testing?'Testing…':'Test Connection'}</button>{!loading&&!canTest&&<span>Connection testing is not available with this backend yet.</span>}{testResult&&<span className={testResult.connected?'rtsp-test-success':'rtsp-test-failure'} role="status">{testResult.connected?'Connection successful.':'Connection failed. Check the camera address and credentials.'}</span>}</div>
      </section>
    </fieldset>
    {error&&<p role="alert" className="form-error">{error}</p>}
    <footer className="form-actions camera-editor-actions"><button type="button" className="secondary-button" disabled={live.busy} onClick={onClose}>Cancel</button><button className="primary-button" disabled={locked||loadFailed||!live.online||(editingConnection&&!supportsWrite)}><Save size={16}/>{loading?'Loading…':live.busy?'Saving…':'Save Camera'}</button></footer>
  </form>;
}
