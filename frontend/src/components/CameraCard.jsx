import { Video, VideoOff, TriangleAlert } from 'lucide-react';
import LiveCameraCard from './LiveCameraCard.jsx';

export default function CameraCard({ camera, monitoring, refreshing, alert, liveMode, ...liveProps }) {
  if (liveMode) return <LiveCameraCard camera={camera} alert={alert} {...liveProps} />;
  const live = camera.connected && monitoring;
  const label = !camera.connected ? "Deshabilitada" : refreshing ? "Conectando" : monitoring ? "Conectada" : "Pausado";
  return (
    <article className={`camera-card ${!camera.connected ? 'is-disabled' : ''} ${alert ? 'has-alert' : ''}`} aria-label={`${camera.name}, ${camera.location}, ${label}`}>
      <header className="camera-header">
        <div className="camera-title"><span className={`dot ${camera.connected ? 'green' : 'gray'}`} /><h2>{camera.name}</h2><span className="camera-location">{camera.location}</span></div>
        <span className={`connection-badge ${camera.connected ? 'connected' : ''}`}>{label}</span>
      </header>
      <div className={`camera-feed ${live ? 'live' : ''}`}>
        <span className="corner top-left" /><span className="corner top-right" /><span className="corner bottom-left" /><span className="corner bottom-right" />
        <span className="camera-id">CAM-{String(camera.id).padStart(2, '0')}</span>
        {camera.streamUrl && live ? <video className="stream" src={camera.streamUrl} autoPlay muted playsInline /> : (
          <div className="feed-placeholder">{alert ? <TriangleAlert size={34} /> : camera.connected ? <Video size={32} strokeWidth={1.2} /> : <VideoOff size={32} strokeWidth={1.2} />}<span>{refreshing && camera.connected ? 'RECONNECTING' : alert ? "CAÍDA DETECTADA" : live ? "VIDEO EN VIVO" : camera.connected ? "MONITOREO PAUSADO" : "CÁMARA DESHABILITADA"}</span></div>
        )}
        {camera.connected && <div className="feed-bottom"><span className={`detection-label ${alert ? 'alert-label' : ''}`}>{alert ? "Caída detectada · Demostración" : live ? "Sin caídas detectadas" : "Detección pausada"}</span></div>}
      </div>
    </article>
  );
}
