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
    {incident && <><div className="fall-dialog-heading"><span className="fall-dialog-icon"><TriangleAlert size={26} /></span><div><h2 id="fall-dialog-title">Possible fall detected</h2><p>VisionWarden · Demo alert</p></div></div>
    <p id="fall-dialog-description">Review the camera and check whether assistance is needed.</p>
    <dl><div><dt>Camera</dt><dd>{incident.cameraName}</dd></div><div><dt>Time</dt><dd>{incident.time}</dd></div><div><dt>Confidence</dt><dd>{incident.confidence.toFixed(1)}%</dd></div><div><dt>Email alert</dt><dd>{incident.notified ? 'Sent · Demo' : 'Not sent'}</dd></div><div><dt>Status</dt><dd>{fallStatuses[incident.status]}</dd></div></dl>
    <p className="field-note">Acknowledging closes this notice. The fall stays in progress until its status is updated.</p>
    <div className="fall-dialog-actions"><button autoFocus className="primary-button" onClick={onAcknowledge}>Acknowledge</button><button className="secondary-button" onClick={onHistory}>View Alert History</button></div></>}
  </dialog>;
}
