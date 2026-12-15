import { useState } from 'react';
import { ArrowLeft, Video, Activity, Save, Search, SlidersHorizontal } from 'lucide-react';
import FallStatus from './FallStatus.jsx';

export function PageHeader({ title, subtitle, onBack }) {
  return <header className="page-heading"><button className="secondary-button" onClick={onBack}><ArrowLeft size={16} />Volver al monitoreo</button><div><h2>{title}</h2><p>{subtitle}</p><p className="preview-note">Demostración · Esta pantalla no está conectada al servicio local ni a la base de datos.</p></div></header>;
}

export function AlertHistory({ history, cameras, onBack, onStatusChange }) {
  const [filter, setFilter] = useState('all');
  const [query, setQuery] = useState('');
  const rows = history.filter(row => (filter === 'all' || String(row.cameraId) === filter) && `${row.date} ${row.time} ${row.cameraName}`.toLowerCase().includes(query.toLowerCase()));
  return <main className="workspace-page"><PageHeader title="Historial de alertas" subtitle="VisionWarden · Registro de caídas" onBack={onBack} />
    <section className="history-section"><div className="history-toolbar"><p><strong>{history.length}</strong> caídas registradas <span className="demo-pill">Demostración</span></p><div className="history-filters"><label className="search-field"><Search size={16} /><input aria-label="Buscar en el historial de alertas" value={query} onChange={event => setQuery(event.target.value)} placeholder="Buscar eventos…" /></label><select aria-label="Filtrar el historial por cámara" value={filter} onChange={event => setFilter(event.target.value)}><option value="all">Todas las cámaras</option>{cameras.map(camera => <option value={camera.id} key={camera.id}>{camera.name}</option>)}</select></div></div>
      <div className="table-container"><table className="history-table"><thead><tr><th>Fecha</th><th>Hora</th><th>Cámara</th><th>Confianza</th><th>Notificación</th><th>Estado de la caída</th></tr></thead><tbody>{rows.map(row => <tr key={row.id}><td>{row.date}</td><td>{row.time}</td><td className="history-camera">{row.cameraName}</td><td><div className="confidence-cell"><span className="confidence-track"><span style={{width:`${row.confidence}%`}} className={row.confidence < 90 ? 'medium' : ''} /></span>{row.confidence.toFixed(1)}%</div></td><td><span className={`notification-badge ${row.notified ? 'sent' : ''}`}>{row.notified ? "Enviado · Demostración" : "No enviado"}</span></td><td><FallStatus incident={row} onChange={onStatusChange} /></td></tr>)}</tbody></table>{!rows.length && <div className="empty-state">No hay eventos que coincidan con los filtros.</div>}</div>
    </section>
  </main>;
}

export function CameraSettings({ cameras, onSave, onBack, notify }) {
  const [draft, setDraft] = useState(() => cameras.map(camera => ({...camera})));
  const [tested, setTested] = useState({});
  const [error, setError] = useState('');
  const changed = JSON.stringify(draft) !== JSON.stringify(cameras);
  const update = (id, key, value) => { setDraft(previous => previous.map(camera => camera.id === id ? {...camera,[key]:value} : camera)); setTested(previous => ({...previous,[id]:null})); setError(''); };
  const validUrl = value => { try { const url = new URL(value); return ['rtsp:','http:','https:'].includes(url.protocol) && Boolean(url.hostname); } catch { return false; } };
  function test(camera) {
    const valid = validUrl(camera.sourceUrl);
    setTested(previous => ({...previous,[camera.id]:valid ? "Demostración: dirección válida. La conexión en vivo requiere el servicio local." : "Ingresá una URL RTSP, HTTP o HTTPS válida."}));
  }
  function save(event) {
    event.preventDefault();
    const invalid = draft.find(camera => !camera.location.trim() || (camera.connected && !validUrl(camera.sourceUrl)));
    if (invalid) { setError(`${invalid.name}: ingresá una ubicación y una dirección válida para las cámaras habilitadas.`); return; }
    onSave(draft.map(camera => ({...camera,location:camera.location.trim(),sourceUrl:camera.sourceUrl.trim()})));
    notify("Configuración de cámaras guardada para esta demostración");
  }
  return <main className="workspace-page"><PageHeader title="Configuración de cámaras" subtitle="VisionWarden · Configuración de cámaras" onBack={onBack} />
    <form onSubmit={save} className="camera-settings-form"><div className="camera-settings-list">{draft.map(camera => <section key={camera.id} className={`panel camera-config ${!camera.connected ? 'config-disabled' : ''}`}><div className="camera-config-heading"><span className="settings-camera-icon"><Video size={21} /></span><div><h3>{camera.name}</h3><span className="config-state"><span className={`dot ${camera.connected ? 'green' : 'gray'}`} />{camera.connected ? "Habilitado · Demostración" : "Deshabilitada"}</span></div><label className="switch-label"><span>{camera.connected ? "Habilitada" : "Deshabilitada"}</span><input className="switch" type="checkbox" aria-label={`Habilitar ${camera.name}`} checked={camera.connected} onChange={event => update(camera.id,'connected',event.target.checked)} /></label></div>
      <div className="camera-config-fields"><label>Ubicación<input aria-label={`${camera.name} ubicación`} value={camera.location} onChange={event => update(camera.id,'location',event.target.value)} maxLength={60} required /></label><label className="source-field">URL de origen<input aria-label={`${camera.name} dirección de origen`} value={camera.sourceUrl} onChange={event => update(camera.id,'sourceUrl',event.target.value)} placeholder="rtsp://camera-ip:554/stream" disabled={!camera.connected} spellCheck={false} /></label><button type="button" className="secondary-button test-button" onClick={() => test(camera)} disabled={!camera.connected}><Activity size={15} />Probar conexión</button></div>{tested[camera.id] && <p className="field-note" role="status">{tested[camera.id]}</p>}</section>)}</div>
      <div className="form-actions"><span className="save-hint">{changed ? "Cambios sin guardar" : "La configuración está actualizada"}</span>{error && <p className="form-error" role="alert">{error}</p>}<button className="primary-button" type="submit" disabled={!changed}><Save size={16} />Guardar configuración</button></div>
    </form>
  </main>;
}

export function DetectionSettings({ settings, onSave, onBack, notify }) {
  const [draft, setDraft] = useState({...settings});
  const [error, setError] = useState('');
  const changed = JSON.stringify(draft) !== JSON.stringify(settings);
  function save(event) {
    event.preventDefault();
    if (draft.emailAlerts && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(draft.email.trim())) {setError("Ingresá un correo electrónico destinatario válido.");return;}
    onSave({...draft,email:draft.email.trim()});notify("Configuración de detección guardada para esta demostración");setError('');
  }
  return <main className="workspace-page"><PageHeader title="Configuración de detección" subtitle="VisionWarden · Detección y notificaciones" onBack={onBack} />
    <form className="detection-settings-form" onSubmit={save}><section className="panel settings-section"><div className="section-title"><SlidersHorizontal size={19} /><h3>Nivel de confianza de detección</h3></div><p className="section-description">Elegí el nivel de confianza necesario para avisar una posible caída.</p><fieldset className="confidence-options"><legend className="sr-only">Confianza de detección</legend>{[{value:'medium',title:"Media",description:"Incluye casos con un nivel de confianza menor."},{value:'high',title:"Alta",description:"Genera avisos con un nivel de confianza mayor."}].map(option => <label key={option.value} className={`confidence-option ${draft.confidence === option.value ? 'selected' : ''}`}><div><strong>{option.title}</strong><input type="radio" name="confidence" value={option.value} checked={draft.confidence === option.value} onChange={() => setDraft({...draft,confidence:option.value})} /></div><p>{option.description}</p></label>)}</fieldset></section>
    <section className="panel settings-section"><div className="email-section-title"><div><h3>Alertas por correo</h3><p className="section-description">Habilitá el envío de notificaciones por correo cuando se detecte una caída.</p></div><input className="switch" type="checkbox" aria-label="Habilitar alertas por correo" checked={draft.emailAlerts} onChange={event => {setDraft({...draft,emailAlerts:event.target.checked});setError('');}} /></div><label className="email-field">Correo electrónico destinatario<input type="email" aria-label="Correo electrónico destinatario" placeholder="Ingresá un correo electrónico" value={draft.email} required={draft.emailAlerts} disabled={!draft.emailAlerts} onChange={event => {setDraft({...draft,email:event.target.value});setError('');}} /></label><p className="field-note">Modo de demostración: no se envían correos.</p></section>
    <div className="form-actions"><span className="save-hint">{changed ? "Cambios sin guardar" : "La configuración está actualizada"}</span>{error && <p className="form-error" role="alert">{error}</p>}<button type="submit" className="primary-button" disabled={!changed}><Save size={16} />Guardar configuración</button></div></form>
  </main>;
}

