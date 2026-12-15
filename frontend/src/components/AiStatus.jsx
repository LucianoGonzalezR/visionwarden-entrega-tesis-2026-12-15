import { ShieldCheck, ShieldOff, LoaderCircle, TriangleAlert, CircleHelp } from 'lucide-react';

const states={
  RUNNING:{label:"IA ENCENDIDA",description:"La detección de caídas está activa.",tone:'on',icon:ShieldCheck},
  STOPPED:{label:"IA APAGADA",description:"La detección automática de caídas está pausada.",tone:'off',icon:ShieldOff},
  STARTING:{label:"INICIANDO IA",description:"Preparando la detección de caídas…",tone:'transition',icon:LoaderCircle},
  STOPPING:{label:"DETENIENDO IA",description:"Deteniendo la detección de caídas…",tone:'transition',icon:LoaderCircle},
  ERROR:{label:"ERROR DE IA",description:"La detección necesita revisión.",tone:'error',icon:TriangleAlert},
  LOADING:{label:"CARGANDO IA",description:"Consultando el estado de la detección…",tone:'unknown',icon:LoaderCircle},
  OFFLINE:{label:"IA NO DISPONIBLE",description:"No se puede confirmar el estado de la detección.",tone:'unknown',icon:CircleHelp},
  MAINTENANCE:{label:'MANTENIMIENTO',description:"Restablecimiento de datos operativos · acciones pausadas.",tone:'unknown',icon:CircleHelp},
};
export const aiState=status=>states[status]||states.OFFLINE;

export default function AiStatus({status,failedCameras=0,runningCameras=0}) {
  const state=aiState(status),Icon=state.icon;
  return <div className={`ai-status-banner ai-${state.tone}`} role="status" aria-live="polite" aria-atomic="true"><span className="ai-status-icon"><Icon size={25} strokeWidth={1.8} className={state.tone==='transition'||status==='LOADING'?'spin':''}/></span><div><strong>{state.label}</strong><p>{state.description}</p>{failedCameras>0&&<p className="partial-ai-warning">{failedCameras} {failedCameras===1?"cámara necesita":"cámaras necesitan"} revisión.{runningCameras>0?" Las demás cámaras continúan.":''}</p>}</div></div>;
}
