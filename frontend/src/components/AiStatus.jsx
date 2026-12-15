import { ShieldCheck, ShieldOff, LoaderCircle, TriangleAlert, CircleHelp } from 'lucide-react';

const states={
  RUNNING:{label:'AI ON',description:'Fall detection is active.',tone:'on',icon:ShieldCheck},
  STOPPED:{label:'AI OFF',description:'Automatic fall detection is paused.',tone:'off',icon:ShieldOff},
  STARTING:{label:'AI STARTING',description:'Preparing fall detection…',tone:'transition',icon:LoaderCircle},
  STOPPING:{label:'AI STOPPING',description:'Stopping fall detection…',tone:'transition',icon:LoaderCircle},
  ERROR:{label:'AI ERROR',description:'Detection needs attention.',tone:'error',icon:TriangleAlert},
  LOADING:{label:'AI LOADING',description:'Checking detection status…',tone:'unknown',icon:LoaderCircle},
  OFFLINE:{label:'AI UNAVAILABLE',description:'Cannot confirm detection status.',tone:'unknown',icon:CircleHelp},
  MAINTENANCE:{label:'MAINTENANCE',description:'Operational data reset · actions paused.',tone:'unknown',icon:CircleHelp},
};
export const aiState=status=>states[status]||states.OFFLINE;

export default function AiStatus({status,failedCameras=0,runningCameras=0}) {
  const state=aiState(status),Icon=state.icon;
  return <div className={`ai-status-banner ai-${state.tone}`} role="status" aria-live="polite" aria-atomic="true"><span className="ai-status-icon"><Icon size={25} strokeWidth={1.8} className={state.tone==='transition'||status==='LOADING'?'spin':''}/></span><div><strong>{state.label}</strong><p>{state.description}</p>{failedCameras>0&&<p className="partial-ai-warning">{failedCameras} {failedCameras===1?'camera needs':'cameras need'} attention.{runningCameras>0?' Other cameras continue.':''}</p>}</div></div>;
}
