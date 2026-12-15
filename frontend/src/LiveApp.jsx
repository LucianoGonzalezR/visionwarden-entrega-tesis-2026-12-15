import {initialMailSetupRequired} from './data/mailHealth.js';
import MailConnectionNotice from './components/MailConnectionNotice.jsx';
import InitialSetup from './components/InitialSetup.jsx';
import {request} from './services/api.js';
import {fullscreenState,setFullscreen,toggleFullscreen} from './services/fullscreen.js';
import { useCallback, useEffect, useRef, useState } from 'react';
import { Menu, X, Clock3, Video, TriangleAlert, Play, Pause, RefreshCw, Check, Monitor, History, SlidersHorizontal, Maximize, Minimize } from 'lucide-react';
import CameraCard from './components/CameraCard.jsx';
import StatusCard from './components/StatusCard.jsx';
import AiStatus, { aiState } from './components/AiStatus.jsx';
import PhysicalStatusPicker from './components/PhysicalStatusPicker.jsx';
import {activeEvent,completedEvent} from './data/eventStates.js';
import {canStartGlobal,canStopGlobal,filterStreamStates} from './data/multicamera.js';
import { AlertHistory, CameraSettings, DetectionSettings } from './components/RealPages.jsx';
import { PhysicalStatus, EventDialog, cameraName, cameraZone, eventTime } from './components/LiveEvents.jsx';
import useVisionWarden from './hooks/useVisionWarden.js';
const getPage=()=>['alert-history','camera-settings','detection-settings'].includes(window.location.hash.slice(1)) ? window.location.hash.slice(1) : 'dashboard';
export default function LiveApp() {
  const live=useVisionWarden();
  const [fullscreen,setFullscreenState]=useState(false),[setup,setSetup]=useState(null),[setupRetry,setSetupRetry]=useState(0),[setupError,setSetupError]=useState('');
  useEffect(()=>{
    let active=true;
    const update=()=>fullscreenState().then(value=>{if(active)setFullscreenState(value);}).catch(()=>{});
    const escape=event=>{if(event.key==='Escape'&&window.pywebview?.api?.set_fullscreen)setFullscreen(false).then(value=>{if(active)setFullscreenState(value);}).catch(()=>{});};
    update();window.addEventListener('pywebviewready',update);document.addEventListener('fullscreenchange',update);document.addEventListener('keydown',escape);
    return()=>{active=false;window.removeEventListener('pywebviewready',update);document.removeEventListener('fullscreenchange',update);document.removeEventListener('keydown',escape);};
  },[]);
  useEffect(()=>{
    if(!live.online||live.maintenance.locked)return;
    const controller=new AbortController();setSetupError('');
    request('/api/setup/status',{signal:controller.signal}).then(value=>setSetup(value)).catch(error=>{
      if(controller.signal.aborted)return;
      if(error.status===404&&!window.pywebview)setSetup({required:false,desktop:false});
      else setSetupError('No se pudo comprobar la configuración inicial. Intentá nuevamente.');
    });
    return()=>controller.abort();
  },[live.online,live.resetEpoch,live.maintenance.locked,setupRetry]);
  const [now,setNow]=useState(new Date()),[page,setPage]=useState(getPage),[menuOpen,setMenuOpen]=useState(false),[notice,setNotice]=useState(''),[popup,setPopup]=useState(null),[streamStates,setStreamStates]=useState({}),[streamEpoch,setStreamEpoch]=useState(0);
  const seen=useRef(new Set()),menuButton=useRef(),closeButton=useRef();
  const streamIds=useRef(new Set());streamIds.current=new Set(live.cameras.filter(c=>c.configured).map(c=>c.id));
  const onStreamState=useCallback((id,state)=>{if(streamIds.current.has(id))setStreamStates(p=>p[id]===state?p:{...p,[id]:state});},[]);
  const configuredIds=live.cameras.filter(c=>c.configured).map(c=>c.id).join(',');
  useEffect(()=>{setStreamStates(p=>filterStreamStates(p,live.cameras));},[configuredIds]);
  const run=async action=>{try{await action();setNotice('Saved to the local backend');return true;}catch(e){setNotice(e.message);return false;}};
  const monitoring=live.status==='RUNNING';
  const label=({RUNNING:'Active',STOPPED:'Stopped',STARTING:'Starting',STOPPING:'Stopping',ERROR:'Error',OFFLINE:'Offline',LOADING:'Loading',MAINTENANCE:'Unconfirmed'})[live.status];
  const recent=live.events.filter(e=>e.id>live.preferences.last_cleared_event_id);
  const pending=live.events.filter(e=>!e.acknowledgedAt);
  useEffect(()=>{const timer=setInterval(()=>setNow(new Date()),1000);const change=()=>{setPage(getPage());setMenuOpen(false);};window.addEventListener('hashchange',change);return()=>{clearInterval(timer);window.removeEventListener('hashchange',change);};},[]);
  useEffect(()=>{document.title=`VisionWarden · ${page==='dashboard'?'Monitoring':page.replaceAll('-',' ')}`;},[page]);
  useEffect(()=>{if(!notice)return;const timer=setTimeout(()=>setNotice(''),5000);return()=>clearTimeout(timer);},[notice]);
  useEffect(()=>{if(menuOpen)closeButton.current?.focus();const escape=e=>{if(e.key==='Escape'&&menuOpen){setMenuOpen(false);menuButton.current?.focus();}};document.addEventListener('keydown',escape);return()=>document.removeEventListener('keydown',escape);},[menuOpen]);
  useEffect(()=>{if(live.maintenance.locked)return;const unseen=live.events.filter(e=>!seen.current.has(e.id)&&!e.acknowledgedAt&&!e.resolvedAt&&e.status==='FALL_DETECTED').sort((a,b)=>a.id-b.id);if(popup===null&&unseen.length){seen.current.add(unseen[0].id);setPopup(unseen[0].id);}},[live.events,popup,live.maintenance.locked]);
  useEffect(()=>{if(live.maintenance.locked){setPopup(null);setNotice('');}},[live.maintenance.locked]);
  useEffect(()=>{seen.current.clear();setPopup(null);setStreamStates({});setNotice('');},[live.resetEpoch]);
  useEffect(()=>{if(popup!==null&&!live.loading&&!live.events.some(event=>event.id===popup))setPopup(null);},[popup,live.events,live.loading]);
  const popupEvent=live.events.find(e=>e.id===popup);
  async function fullScreen(){try{setFullscreenState(await toggleFullscreen());}catch{setNotice('Full screen could not be opened.');}}
  const back=()=>{window.location.hash='dashboard';};
  if(!live.maintenance.locked&&initialMailSetupRequired(setup))return <InitialSetup live={live} onDone={()=>{setSetup(previous=>({...previous,required:false,completed:true}));setSetupRetry(value=>value+1);}}/>;
  if(!setup&&!live.maintenance.locked)return <main className="setup-loading"><h1>VisionWarden</h1><p role="status">{setupError||'Preparando la aplicación…'}</p>{setupError&&<button className="secondary-button" onClick={()=>setSetupRetry(value=>value+1)}>Reintentar</button>}{!live.online&&<p>Esperando conexión con el servicio local…</p>}</main>;
  return <div className="app-shell"><header className="topbar"><a className="brand" href="#dashboard"><span className="brand-mark"><img src="/visionwarden-mark.svg" alt=""/></span><span><h1>VisionWarden</h1><span className="brand-subtitle">Vision-based fall detection</span></span></a><div className="system-meta"><span className={`system-state ai-header-state ai-${aiState(live.status).tone}`}><span className="dot"/>{aiState(live.status).label}</span><span className="date">{now.toLocaleDateString('en-US',{weekday:'short',month:'short',day:'numeric',year:'numeric'})}</span><time>{now.toLocaleTimeString('en-GB')}</time></div><div className="header-actions"><button className="menu-button fullscreen-button" onClick={fullScreen} aria-pressed={fullscreen} title={fullscreen?'Exit full screen (Esc)':'Enter full screen'}>{fullscreen?<Minimize size={16}/>:<Maximize size={16}/>}<span>{fullscreen?'Exit full screen':'Full screen'}</span></button><button ref={menuButton} className="menu-button" aria-expanded={menuOpen} aria-controls="main-menu" onClick={()=>setMenuOpen(!menuOpen)}><Menu size={16}/>Menu</button></div></header>
  {live.maintenance.locked&&<div className="maintenance-banner" role="status">{live.maintenance.phase==='pending'?'Restablecimiento en curso. Las acciones y reconexiones están pausadas.':'Datos operativos pendientes de revisión. Las acciones están pausadas.'}<a href="#detection-settings">Revisar en Settings</a></div>}
  <MailConnectionNotice live={live} urgent={Boolean(popupEvent)} knownGoogleSender={setup?.provider==='GMAIL_OAUTH2'} onCompleted={()=>setSetupRetry(value=>value+1)}/>
  {page==='dashboard'&&<main className="dashboard"><section className="camera-grid" aria-label="Camera monitoring">{live.cameras.map(camera=><CameraCard key={camera.id} camera={camera} liveMode monitorStatus={live.status} backendOnline={live.online&&live.sessionReady&&!live.maintenance.locked} maintenance={live.maintenance.locked} streamToken={String(camera.id)+'-'+streamEpoch+'-'+live.sessionEpoch} streamState={streamStates[camera.id]} onStreamState={onStreamState} alert={live.events.some(e=>e.cameraId===camera.id&&activeEvent(e))} />)}</section><aside className="sidebar"><section className="panel overview"><h2 className="eyebrow">System overview</h2><div className="overview-grid"><AiStatus status={live.status} failedCameras={live.monitor?.failedCameras} runningCameras={live.monitor?.runningCameras}/><StatusCard icon={Video} label="Live cameras" value={live.cameras.filter(c=>c.connected&&streamStates[c.id]==='live').length} tone="blue"/><StatusCard icon={TriangleAlert} label="Pending notices" value={live.summary.unacknowledged??pending.length} tone={pending.length?'red':'green'}/></div></section><section className="panel controls"><h2 className="eyebrow">Controls</h2><button className="control-button start" disabled={!live.online||live.busy||!canStartGlobal(live.monitor,live.cameras)} onClick={()=>run(live.start)}><Play size={14}/>Start Monitoring</button><button className="control-button stop" disabled={!live.online||live.busy||!canStopGlobal(live.monitor)} onClick={()=>run(live.stop)}><Pause size={14}/>Stop Monitoring</button><button className="control-button refresh" disabled={live.busy} onClick={async()=>{await live.refresh();setStreamEpoch(value=>value+1);}}><RefreshCw size={14}/>Refresh Cameras</button><button className="control-button refresh" onClick={()=>{window.location.hash='alert-history';}}><History size={14}/>Alert History</button>{live.error&&<p role="alert" className="monitor-error">{live.error}</p>}</section><section className="panel events"><div className="events-heading"><h2 className="eyebrow">Recent Events</h2><button className="clear-events" disabled={!live.online||live.busy||!recent.length} onClick={()=>run(live.clear)} title="Clear quick view only; history is kept">Clear</button></div><label className="alerts-filter"><input type="checkbox" checked={live.preferences.only_alerts} disabled={live.busy||!live.online} onChange={e=>run(()=>live.onlyAlerts(e.target.checked))}/>Only alerts</label>{!live.capabilities.manualStatus&&<p className="manual-state-note">Manual state changes need a backend update.</p>}<div className="event-list">{recent.map(e=><article key={e.id} className={`event alert ${completedEvent(e)?'resolved '+e.status.toLowerCase():e.status==='UNKNOWN'?'is-unknown':''}`}><h3>Fall detected</h3><p><span className="event-zone">{cameraZone(e,live.cameras)}</span><time dateTime={e.detectedAt}>{eventTime(e.detectedAt)}</time></p><div className="event-status"><PhysicalStatusPicker event={e} showSource={false} available={live.capabilities.manualStatus} disabled={live.busy||!live.online} onChange={(id,state)=>run(()=>live.changeStatus(id,state))}/><button className="clear-events" disabled={live.busy||!live.online||!!e.acknowledgedAt} onClick={()=>run(()=>live.acknowledge(e.id))}>{e.acknowledgedAt?'Acknowledged':'Acknowledge'}</button></div></article>)}{!recent.length&&<p className="events-empty">{live.loading?'Loading events…':'No recent alerts.'}</p>}</div></section></aside></main>}
  {page==='alert-history'&&<AlertHistory key={live.resetEpoch} live={live} onBack={back} run={run}/>}{page==='camera-settings'&&<CameraSettings key={live.resetEpoch} live={live} onBack={back} run={run}/>}{page==='detection-settings'&&<DetectionSettings key={live.resetEpoch} live={live} onBack={back} run={run}/>}
  <footer className="footer"><div><span>System running locally</span><span>{live.online?'Live backend':'Backend unavailable'}</span><span>Detection: {label}</span></div><span>VisionWarden · Academic Prototype</span></footer><div className={`toast ${notice?'visible':''}`} role="status"><Check size={16}/>{notice}</div><EventDialog urgent event={popupEvent} cameras={live.cameras} busy={live.busy} onClose={()=>setPopup(null)} onAcknowledge={async id=>{if(await run(()=>live.acknowledge(id)))setPopup(null);}}/>
  {menuOpen&&<><button className="menu-backdrop" aria-label="Close menu" tabIndex={-1} onClick={()=>setMenuOpen(false)}/><nav id="main-menu" className="menu-popover" aria-label="Main menu"><div className="menu-heading"><span>Menu</span><button ref={closeButton} className="icon-button" onClick={()=>{setMenuOpen(false);menuButton.current?.focus();}} aria-label="Close menu"><X size={18}/></button></div>{[{id:'dashboard',title:'Monitoring dashboard',icon:Monitor},{id:'alert-history',title:'Alert History',icon:History},{id:'camera-settings',title:'Camera Settings',icon:Video},{id:'detection-settings',title:'Detection Settings',icon:SlidersHorizontal}].map(item=><a key={item.id} href={`#${item.id}`} aria-current={page===item.id?'page':undefined} onClick={()=>setMenuOpen(false)}><span className="menu-item-icon">{page===item.id?<Check size={17}/>:<item.icon size={17}/>}</span>{item.title}</a>)}</nav></>}
  </div>;
}
