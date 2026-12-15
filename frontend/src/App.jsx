import { useCallback, useEffect, useRef, useState } from 'react';
import { Menu, X, Clock3, Video, TriangleAlert, Play, Pause, RefreshCw, Check, Monitor, History, SlidersHorizontal, Maximize, Minimize } from 'lucide-react';
import CameraCard from './components/CameraCard.jsx';
import StatusCard from './components/StatusCard.jsx';
import FallStatus from './components/FallStatus.jsx';
import FallAlertDialog from './components/FallAlertDialog.jsx';
import { updateIncidentStatus } from './data/incidentStatus.js';
import { initialCameras, initialEvents, initialHistory } from './data/mockData.js';
import { AlertHistory, CameraSettings, DetectionSettings } from './components/Pages.jsx';
import { DEMO_MODE } from './services/api.js';
import useMonitor from './hooks/useMonitor.js';

const getTime = (date) => date.toLocaleTimeString('en-GB', { hour12: false });
const getPage = () => ['alert-history','camera-settings','detection-settings'].includes(window.location.hash.slice(1)) ? window.location.hash.slice(1) : 'dashboard';

export default function App() {
  const [now, setNow] = useState(new Date());
  const [demoMonitoring, setMonitoring] = useState(true);
  const [demoRefreshing, setRefreshing] = useState(false);
  const [menuOpen, setMenuOpen] = useState(false);
  const [fullscreen, setFullscreen] = useState(Boolean(document.fullscreenElement));
  const [events, setEvents] = useState(DEMO_MODE ? initialEvents : []);
  const [alerts, setAlerts] = useState(DEMO_MODE ? [{id:'history-2',cameraId:1}] : []);
  const [onlyAlerts, setOnlyAlerts] = useState(false);
  const [popupQueue, setPopupQueue] = useState([]);
  const [notice, setNotice] = useState('');
  const [page, setPage] = useState(getPage);
  const [demoCameras, setCameras] = useState(initialCameras);
  const [history, setHistory] = useState(initialHistory);
  const [settings, setSettings] = useState({ confidence:'high',emailAlerts:false,email:'' });
  const refreshTimer = useRef();
  const menuButton = useRef();
  const closeButton = useRef();
  const live = useMonitor(!DEMO_MODE);
  const cameras = DEMO_MODE ? demoCameras : live.cameras;
  const monitoring = DEMO_MODE ? demoMonitoring : live.running;
  const refreshing = DEMO_MODE ? demoRefreshing : live.refreshing;
  const [streamStates,setStreamStates] = useState({});
  const onStreamState = useCallback((id,state)=>setStreamStates(previous=>previous[id] === state ? previous : {...previous,[id]:state}),[]);
  const cameraCount = cameras.filter(camera => camera.connected && (DEMO_MODE || streamStates[camera.id] === 'live')).length;
  const monitorLabel = DEMO_MODE ? monitoring ? 'Active' : 'Paused' : ({LOADING:'Loading',OFFLINE:'Offline',STARTING:'Starting',RUNNING:'Active',STOPPING:'Stopping',STOPPED:'Stopped',ERROR:'Error'}[live.status] || 'Unknown');
  const time = getTime(now);
  const backToMonitoring = () => { window.location.hash = 'dashboard'; };

  useEffect(() => {
    const updateFullscreen = () => setFullscreen(Boolean(document.fullscreenElement));
    document.addEventListener('fullscreenchange', updateFullscreen);
    return () => document.removeEventListener('fullscreenchange', updateFullscreen);
  }, []);

  async function toggleFullscreen() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await document.documentElement.requestFullscreen();
    } catch {
      setNotice('Full screen could not be opened. Please try again in Chrome.');
    }
  }

  useEffect(() => {
    const updatePage = () => {setPage(getPage());setMenuOpen(false);};
    window.addEventListener('hashchange',updatePage);
    return () => window.removeEventListener('hashchange',updatePage);
  }, []);
  useEffect(() => {
    const titles = {dashboard:'Monitoring Dashboard','alert-history':'Alert History','camera-settings':'Camera Settings','detection-settings':'Detection Settings'};
    document.title = `VisionWarden · ${titles[page]}`;
  }, [page]);

  useEffect(() => {
    const timer = setInterval(() => setNow(new Date()), 1000);
    return () => { clearInterval(timer); clearTimeout(refreshTimer.current); };
  }, []);
  useEffect(() => {
    if (!notice) return;
    const timer = setTimeout(() => setNotice(''), 4000);
    return () => clearTimeout(timer);
  }, [notice]);
  useEffect(() => {
    if (!menuOpen) return;
    closeButton.current?.focus();
    const escape = event => { if (event.key === 'Escape') { setMenuOpen(false); menuButton.current?.focus(); } };
    document.addEventListener('keydown', escape);
    return () => document.removeEventListener('keydown', escape);
  }, [menuOpen]);

  function addEvent(title, detail, type = 'info', incidentId) {
    setEvents(previous => [{ id: crypto.randomUUID(), title, detail, type, incidentId, time: getTime(new Date()) }, ...previous].slice(0, 20));
  }
  function changeFallStatus(id, status, source = 'manual') {
    setHistory(previous => updateIncidentStatus(previous, id, status, source));
    if (!DEMO_MODE) {setNotice('Demo preview updated. The backend was not changed.');return;}
    const incident = history.find(row => row.id === id);
    if (!incident) return;
    setAlerts(previous => status === 'in_progress' ? (previous.some(alert => alert.id === id) ? previous : [...previous,{id,cameraId:incident.cameraId}]) : previous.filter(alert => alert.id !== id));
    setNotice('Fall status updated');
  }
  function toggleMonitoring(active) {
    if (!DEMO_MODE) {if(active) live.start();else live.stop();return;}
    setMonitoring(active);
    addEvent(active ? 'System started' : 'Monitoring stopped', 'All cameras');
    setNotice(active ? 'Monitoring started' : 'Monitoring paused');
  }
  function refreshCameras() {
    if (!DEMO_MODE) {live.refresh();return;}
    setRefreshing(true);
    refreshTimer.current = setTimeout(() => {
      setRefreshing(false);
      addEvent('Cameras refreshed', `${cameraCount} connected cameras`);
      setNotice('Demo cameras refreshed');
    }, 1200);
  }
  function simulateAlert() {
    if (!DEMO_MODE) return;
    const camera = cameras.find(item => item.connected);
    if (!camera) return;
    const alert = { id: crypto.randomUUID(), cameraId: camera.id };
    setAlerts(previous => [...previous, alert]);
    setPopupQueue(previous => [...previous, alert.id]);
    const date = new Date();
    const localDate = `${date.getFullYear()}-${String(date.getMonth()+1).padStart(2,'0')}-${String(date.getDate()).padStart(2,'0')}`;
    setHistory(previous => [{ id:alert.id,date:localDate,time:getTime(date),cameraId:camera.id,cameraName:`${camera.name} – ${camera.location}`,confidence:settings.confidence === 'high' ? 97.2 : 88.9,notified:settings.emailAlerts,status:'in_progress',statusSource:'demo',statusUpdatedAt:date.toISOString() },...previous]);
    addEvent('Fall detected · Demo', camera.name, 'alert', alert.id);
    setNotice(`Demo alert generated on ${camera.name}`);
  }
  function acknowledgeAlerts() {
    setAlerts([]);
    addEvent('Alerts acknowledged', 'Operator');
    setNotice('All demo alerts acknowledged');
  }
  function closeMenu() { setMenuOpen(false); menuButton.current?.focus(); }
  function acknowledgePopup() {
    const id = popupQueue[0];
    setAlerts(previous => previous.filter(alert => alert.id !== id));
    setPopupQueue(previous => previous.slice(1));
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <a className="brand" href="#dashboard" aria-label="VisionWarden home"><span className="brand-mark"><img src="/visionwarden-mark.svg" alt="" /></span><span><h1>VisionWarden</h1><span className="brand-subtitle">Vision-based fall detection</span></span></a>
        <div className="system-meta"><span className="system-state"><span className={`dot ${monitoring ? 'green' : 'gray'}`} />System {monitorLabel}</span><span className="date">{now.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric', year: 'numeric' })}</span><time>{time}</time><span className="operator">Local System</span></div>
        <div className="header-actions">
          {document.fullscreenEnabled && <button className="menu-button fullscreen-button" onClick={toggleFullscreen} aria-label={fullscreen ? 'Exit full screen' : 'Enter full screen'} title={fullscreen ? 'Exit full screen (Esc)' : 'Enter full screen'} aria-pressed={fullscreen}>{fullscreen ? <Minimize size={16} /> : <Maximize size={16} />}<span>{fullscreen ? 'Exit full screen' : 'Full screen'}</span></button>}
          <button ref={menuButton} className="menu-button" aria-expanded={menuOpen} aria-controls="main-menu" onClick={() => setMenuOpen(!menuOpen)}><Menu size={16} />Menu</button>
        </div>
      </header>

      {page === 'dashboard' && <main id="dashboard" className="dashboard">
        <section className="camera-grid" aria-label="Camera monitoring">
          {cameras.map(camera => <CameraCard key={camera.id} camera={camera} monitoring={monitoring} refreshing={refreshing} alert={DEMO_MODE && history.some(incident => incident.cameraId === camera.id && incident.status === 'in_progress')} liveMode={!DEMO_MODE} monitorStatus={live.command === 'stop' ? 'STOPPING' : live.status} backendOnline={live.online} streamToken={`${live.monitor?.sessionId || 'session'}-${live.streamRevision}`} streamState={streamStates[camera.id]} onStreamState={onStreamState} />)}
        </section>
        <aside className="sidebar" aria-label="Monitoring controls and events">
          <section className="panel overview" aria-label="System overview"><h2 className="eyebrow">System overview</h2><div className="overview-grid">
            <StatusCard icon={Clock3} label="Monitoring" value={monitorLabel} tone={monitoring ? 'green' : 'neutral'} />
            <StatusCard icon={Video} label="Connected cameras" value={cameraCount} tone="blue" />
            <StatusCard icon={TriangleAlert} label="Pending alerts" value={DEMO_MODE ? alerts.length : '—'} tone={DEMO_MODE ? alerts.length ? 'red' : 'green' : 'neutral'} />
            <StatusCard icon={Play} label="Detection mode" value={monitoring ? 'Real-time' : !DEMO_MODE && !live.online ? 'Unavailable' : 'Standby'} tone="blue" />
          </div></section>
          <section className="panel controls"><h2 className="eyebrow">Controls</h2>
            <button className="control-button start" onClick={() => toggleMonitoring(true)} disabled={DEMO_MODE ? monitoring : !live.canStart || live.busy}><Play size={14} fill="currentColor" />{!DEMO_MODE && live.command === 'start' ? 'Starting…' : 'Start Monitoring'}</button>
            <button className="control-button stop" onClick={() => toggleMonitoring(false)} disabled={DEMO_MODE ? !monitoring : !live.canStop || Boolean(live.command)}><Pause size={14} />{!DEMO_MODE && live.command === 'stop' ? 'Stopping…' : 'Stop Monitoring'}</button>
            <button className="control-button refresh" onClick={refreshCameras} disabled={refreshing || (!DEMO_MODE && Boolean(live.command))}><RefreshCw size={14} className={refreshing ? 'spin' : ''} />{refreshing ? 'Refreshing…' : 'Refresh Cameras'}</button>
            <button className="control-button simulate" onClick={simulateAlert} title={DEMO_MODE ? 'Generate a demo alert' : 'Available only in demo mode'} disabled={!DEMO_MODE || !monitoring || refreshing || !cameraCount}><TriangleAlert size={14} />Simulate Alert</button>
            {!DEMO_MODE && live.error && <p className="monitor-error" role="alert">{live.error}</p>}
            {alerts.length > 0 && <button className="control-button acknowledge" onClick={acknowledgeAlerts}><Check size={14} />Acknowledge ({alerts.length})</button>}
          </section>
          <section className="panel events"><div className="events-heading"><h2 className="eyebrow">Recent Events</h2><button className="clear-events" disabled={!DEMO_MODE || !events.length} title="Clear this view; alert history is kept" onClick={() => {setEvents([]);setNotice('Recent events cleared. Alert history is kept.');}}>Clear</button></div><label className="alerts-filter"><input type="checkbox" checked={onlyAlerts} disabled={!DEMO_MODE} onChange={event => setOnlyAlerts(event.target.checked)} />Only alerts</label><div className="event-list" aria-live="polite" aria-relevant="additions">{events.filter(event => !onlyAlerts || event.type === 'alert').map(event => {const incident = history.find(row => row.id === event.incidentId);return <article key={event.id} className={`event ${event.type} ${incident && incident.status !== 'in_progress' ? 'resolved' : ''}`}><h3>{event.title}</h3><p>{event.detail} · {event.time}</p>{incident && <FallStatus incident={incident} onChange={changeFallStatus} />}</article>;})}{!events.some(event => !onlyAlerts || event.type === 'alert') && <p className="events-empty">{!DEMO_MODE ? 'Live alerts will be connected in the next stage.' : onlyAlerts ? 'No recent alerts.' : 'No recent events.'}</p>}</div></section>
        </aside>
      </main>}
      {page === 'alert-history' && <AlertHistory history={history} cameras={demoCameras} onBack={backToMonitoring} onStatusChange={changeFallStatus} />}
      {page === 'camera-settings' && <CameraSettings cameras={demoCameras} onSave={updated => {setCameras(updated);if(DEMO_MODE) {setAlerts(previous => previous.filter(alert => updated.some(camera => camera.id === alert.cameraId && camera.connected)));addEvent('Camera settings saved','Configuration');}}} onBack={backToMonitoring} notify={setNotice} />}
      {page === 'detection-settings' && <DetectionSettings settings={settings} onSave={updated => {setSettings(updated);if(DEMO_MODE) addEvent('Detection settings saved','Configuration');}} onBack={backToMonitoring} notify={setNotice} />}
      <footer className="footer"><div><span>System running locally</span><span>{DEMO_MODE ? 'Demo mode' : 'Live backend'}</span><span>Status: {refreshing ? 'Refreshing' : monitorLabel}</span></div><span><span className={`dot ${DEMO_MODE || live.online ? 'green' : 'gray'}`} />VisionWarden v0.1.0 · Academic Prototype</span></footer>
      <div className={`toast ${notice ? 'visible' : ''}`} role="status"><Check size={16} />{notice}</div>
      <FallAlertDialog incident={history.find(incident => incident.id === popupQueue[0])} onAcknowledge={acknowledgePopup} onHistory={() => {acknowledgePopup();window.location.hash='alert-history';}} />
      {menuOpen && <><button className="menu-backdrop" tabIndex={-1} aria-label="Close menu" onClick={closeMenu} /><nav id="main-menu" className="menu-popover" aria-label="Main menu"><div className="menu-heading"><span>Menu</span><button ref={closeButton} className="icon-button" aria-label="Close menu" onClick={closeMenu}><X size={18} /></button></div>{[{id:'dashboard',title:'Monitoring dashboard',icon:Monitor},{id:'alert-history',title:'Alert History',icon:History},{id:'camera-settings',title:'Camera Settings',icon:Video},{id:'detection-settings',title:'Detection Settings',icon:SlidersHorizontal}].map(item => <a key={item.id} href={`#${item.id}`} aria-current={page === item.id ? 'page' : undefined} onClick={closeMenu}><span className="menu-item-icon" aria-hidden="true">{page === item.id ? <Check size={17} /> : <item.icon size={17} />}</span><span>{item.title}</span></a>)}</nav></>}
    </div>
  );
}


