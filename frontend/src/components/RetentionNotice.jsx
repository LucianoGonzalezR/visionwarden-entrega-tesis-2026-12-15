import {Clock3,TriangleAlert} from 'lucide-react';
import {RETENTION_NOTICE} from '../data/retention.js';
export default function RetentionNotice({retention}) {
  return <div className="retention-notice"><Clock3 size={18}/><div><p>{RETENTION_NOTICE}</p>{retention?.pending&&<small className="retention-warning" role="status"><TriangleAlert size={13}/>Limpieza pendiente. El backend volverá a intentarlo; no hace falta restablecer la aplicación.</small>}{retention&&retention.available===false&&<small>La política no pudo verificarse con el backend en este momento.</small>}</div></div>;
}
