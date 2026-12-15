import { useEffect, useRef } from 'react';
import { TriangleAlert } from 'lucide-react';
import { fallStatuses } from './FallStatus.jsx';

export default function FallAlertDialog({ incident, onAcknowledge, onHistory }) {
  const dialog = useRef();
  useEffect(() => {
    const element = dialog.current;
    if (incident && !element.open) element.showModal();
    if (!incident && element.open) element.close();
  }, [incident]);
  return <dialog ref={dialog} className="fall-dialog" aria-labelledby="fall-dialog-title" aria-describedby="fall-dialog-description" onCancel={event => {event.preventDefault();onAcknowledge();}}>
    {incident && <><div className="fall-dialog-heading"><span className="fall-dialog-icon"><TriangleAlert size={26} /></span><div><h2 id="fall-dialog-title">Posible caída detectada</h2><p>VisionWarden · Alerta de demostración</p></div></div>
    <p id="fall-dialog-description">Revisá la cámara y comprobá si hace falta asistencia.</p>
    <dl><div><dt>Cámara</dt><dd>{incident.cameraName}</dd></div><div><dt>Hora</dt><dd>{incident.time}</dd></div><div><dt>Confianza</dt><dd>{incident.confidence.toFixed(1)}%</dd></div><div><dt>Alerta por correo</dt><dd>{incident.notified ? "Enviado · Demostración" : "No enviado"}</dd></div><div><dt>Estado</dt><dd>{fallStatuses[incident.status]}</dd></div></dl>
    <p className="field-note">Reconocer cierra este aviso. La caída sigue en curso hasta que se actualice su estado.</p>
    <div className="fall-dialog-actions"><button autoFocus className="primary-button" onClick={onAcknowledge}>Reconocer</button><button className="secondary-button" onClick={onHistory}>Ver historial de alertas</button></div></>}
  </dialog>;
}
