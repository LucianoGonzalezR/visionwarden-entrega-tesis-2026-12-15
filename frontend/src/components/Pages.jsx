import { useState } from 'react';
import { ArrowLeft, Video, Activity, Save, Search, SlidersHorizontal } from 'lucide-react';
import FallStatus from './FallStatus.jsx';

export function PageHeader({ title, subtitle, onBack }) {
  return <header className="page-heading"><button className="secondary-button" onClick={onBack}><ArrowLeft size={16} />Back to Monitoring</button><div><h2>{title}</h2><p>{subtitle}</p><p className="preview-note">Demo preview · This page is not connected to Python or SQLite yet.</p></div></header>;
}

export function AlertHistory({ history, cameras, onBack, onStatusChange }) {
  const [filter, setFilter] = useState('all');
  const [query, setQuery] = useState('');
  const rows = history.filter(row => (filter === 'all' || String(row.cameraId) === filter) && `${row.date} ${row.time} ${row.cameraName}`.toLowerCase().includes(query.toLowerCase()));
  return <main className="workspace-page"><PageHeader title="Alert History" subtitle="VisionWarden · Fall detection event log" onBack={onBack} />
    <section className="history-section"><div className="history-toolbar"><p><strong>{history.length}</strong> fall events recorded <span className="demo-pill">Demo</span></p><div className="history-filters"><label className="search-field"><Search size={16} /><input aria-label="Search alert history" value={query} onChange={event => setQuery(event.target.value)} placeholder="Search events…" /></label><select aria-label="Filter history by camera" value={filter} onChange={event => setFilter(event.target.value)}><option value="all">All cameras</option>{cameras.map(camera => <option value={camera.id} key={camera.id}>{camera.name}</option>)}</select></div></div>
      <div className="table-container"><table className="history-table"><thead><tr><th>Date</th><th>Time</th><th>Camera</th><th>Confidence</th><th>Notification</th><th>Fall status</th></tr></thead><tbody>{rows.map(row => <tr key={row.id}><td>{row.date}</td><td>{row.time}</td><td className="history-camera">{row.cameraName}</td><td><div className="confidence-cell"><span className="confidence-track"><span style={{width:`${row.confidence}%`}} className={row.confidence < 90 ? 'medium' : ''} /></span>{row.confidence.toFixed(1)}%</div></td><td><span className={`notification-badge ${row.notified ? 'sent' : ''}`}>{row.notified ? 'Sent · Demo' : 'Not sent'}</span></td><td><FallStatus incident={row} onChange={onStatusChange} /></td></tr>)}</tbody></table>{!rows.length && <div className="empty-state">No events match your filters.</div>}</div>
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
    setTested(previous => ({...previous,[camera.id]:valid ? 'Demo: valid source URL. Live connection requires the backend.' : 'Enter a valid RTSP, HTTP or HTTPS URL.'}));
  }
  function save(event) {
    event.preventDefault();
    const invalid = draft.find(camera => !camera.location.trim() || (camera.connected && !validUrl(camera.sourceUrl)));
    if (invalid) { setError(`${invalid.name}: enter a location and a valid source URL for enabled cameras.`); return; }
    onSave(draft.map(camera => ({...camera,location:camera.location.trim(),sourceUrl:camera.sourceUrl.trim()})));
    notify('Camera settings saved for this demo session');
  }
  return <main className="workspace-page"><PageHeader title="Camera Settings" subtitle="VisionWarden · Camera configuration" onBack={onBack} />
    <form onSubmit={save} className="camera-settings-form"><div className="camera-settings-list">{draft.map(camera => <section key={camera.id} className={`panel camera-config ${!camera.connected ? 'config-disabled' : ''}`}><div className="camera-config-heading"><span className="settings-camera-icon"><Video size={21} /></span><div><h3>{camera.name}</h3><span className="config-state"><span className={`dot ${camera.connected ? 'green' : 'gray'}`} />{camera.connected ? 'Enabled · Demo' : 'Disabled'}</span></div><label className="switch-label"><span>{camera.connected ? 'Enabled' : 'Disabled'}</span><input className="switch" type="checkbox" aria-label={`Enable ${camera.name}`} checked={camera.connected} onChange={event => update(camera.id,'connected',event.target.checked)} /></label></div>
      <div className="camera-config-fields"><label>Location<input aria-label={`${camera.name} location`} value={camera.location} onChange={event => update(camera.id,'location',event.target.value)} maxLength={60} required /></label><label className="source-field">Source URL<input aria-label={`${camera.name} source URL`} value={camera.sourceUrl} onChange={event => update(camera.id,'sourceUrl',event.target.value)} placeholder="rtsp://camera-ip:554/stream" disabled={!camera.connected} spellCheck={false} /></label><button type="button" className="secondary-button test-button" onClick={() => test(camera)} disabled={!camera.connected}><Activity size={15} />Test Connection</button></div>{tested[camera.id] && <p className="field-note" role="status">{tested[camera.id]}</p>}</section>)}</div>
      <div className="form-actions"><span className="save-hint">{changed ? 'Unsaved changes' : 'Settings are up to date'}</span>{error && <p className="form-error" role="alert">{error}</p>}<button className="primary-button" type="submit" disabled={!changed}><Save size={16} />Save Settings</button></div>
    </form>
  </main>;
}

export function DetectionSettings({ settings, onSave, onBack, notify }) {
  const [draft, setDraft] = useState({...settings});
  const [error, setError] = useState('');
  const changed = JSON.stringify(draft) !== JSON.stringify(settings);
  function save(event) {
    event.preventDefault();
    if (draft.emailAlerts && !/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(draft.email.trim())) {setError('Enter a valid destination email address.');return;}
    onSave({...draft,email:draft.email.trim()});notify('Detection settings saved for this demo session');setError('');
  }
  return <main className="workspace-page"><PageHeader title="Detection Settings" subtitle="VisionWarden · Detection and notifications" onBack={onBack} />
    <form className="detection-settings-form" onSubmit={save}><section className="panel settings-section"><div className="section-title"><SlidersHorizontal size={19} /><h3>Detection Confidence Level</h3></div><p className="section-description">Choose the confidence level required to flag a possible fall.</p><fieldset className="confidence-options"><legend className="sr-only">Detection confidence</legend>{[{value:'medium',title:'Medium',description:'Includes cases with a lower confidence score.'},{value:'high',title:'High',description:'Flags cases with a higher confidence score.'}].map(option => <label key={option.value} className={`confidence-option ${draft.confidence === option.value ? 'selected' : ''}`}><div><strong>{option.title}</strong><input type="radio" name="confidence" value={option.value} checked={draft.confidence === option.value} onChange={() => setDraft({...draft,confidence:option.value})} /></div><p>{option.description}</p></label>)}</fieldset></section>
    <section className="panel settings-section"><div className="email-section-title"><div><h3>Email Alerts</h3><p className="section-description">Enable email notifications for detected fall events.</p></div><input className="switch" type="checkbox" aria-label="Enable email alerts" checked={draft.emailAlerts} onChange={event => {setDraft({...draft,emailAlerts:event.target.checked});setError('');}} /></div><label className="email-field">Destination email address<input type="email" aria-label="Destination email address" placeholder="Enter an email address" value={draft.email} required={draft.emailAlerts} disabled={!draft.emailAlerts} onChange={event => {setDraft({...draft,email:event.target.value});setError('');}} /></label><p className="field-note">Demo mode: emails are not sent.</p></section>
    <div className="form-actions"><span className="save-hint">{changed ? 'Unsaved changes' : 'Settings are up to date'}</span>{error && <p className="form-error" role="alert">{error}</p>}<button type="submit" className="primary-button" disabled={!changed}><Save size={16} />Save Settings</button></div></form>
  </main>;
}

