export const VIDEO_FRESH_MS=2500;
const analysisStates=['STARTING','RUNNING','ERROR','STOPPING','STOPPED','DISABLED'];
const count=value=>Number.isInteger(value)&&value>=0?value:null;
export function normalizeWorkers(rows) {
  return rows.map(row=>{
    if(!Number.isInteger(row.camera_id)||row.camera_id<1)throw new Error("La identificación del proceso de cámara es inesperada.");
    const sessionId=typeof row.session_id==='string'?row.session_id:null;
    const status=analysisStates.includes(row.status)?row.status:'UNKNOWN';
    const observationAvailable=row.observation_available===true&&status==='RUNNING';
    const tracks=observationAvailable&&sessionId&&Array.isArray(row.tracks)?row.tracks.filter(track=>Number.isInteger(track.id)).map(track=>({id:track.id,key:JSON.stringify([row.camera_id,sessionId,track.id]),cameraId:row.camera_id,sessionId})):[];
    return {cameraId:row.camera_id,status,sessionId,hasError:Boolean(row.error),observationAvailable,peopleDetected:observationAvailable?count(row.people_detected):null,tracks,observedAt:Date.now()};
  });
}
export function cameraVideoFresh(camera,now=Date.now()) {
  return camera.videoAvailable===true&&(camera.frameAgeMs??0)+Math.max(0,now-(camera.videoCheckedAt??now))<=VIDEO_FRESH_MS;
}
export function attachCameraAnalysis(camera,monitor,{online=true,locked=false,now=Date.now()}={}) {
  const worker=monitor?.cameras?.find(row=>row.cameraId===camera.id);
  const analysisStatus=worker?.status||camera.analysisStatus||camera.runtimeStatus||'UNKNOWN';
  const observationAvailable=online&&!locked&&worker?.observationAvailable===true&&now-worker.observedAt<=VIDEO_FRESH_MS;
  return {...camera,connected:online&&!locked&&camera.enabled&&camera.streamSupported&&cameraVideoFresh(camera,now),analysisStatus,analysisFailed:analysisStatus==='ERROR'||worker?.hasError===true||camera.analysisFailed===true,workerSession:worker?.sessionId||null,observationAvailable,peopleDetected:observationAvailable?worker.peopleDetected:null,tracks:observationAvailable?worker.tracks:[]};
}
export function canStartGlobal(monitor,cameras) {
  return !monitor?.monitoringEnabled&&monitor?.status!=='STOPPING'&&cameras.some(camera=>camera.configured&&camera.enabled&&camera.streamSupported);
}
export function canStopGlobal(monitor) {return monitor?.monitoringEnabled===true&&monitor.status!=='STOPPING';}
export function cameraChangesLocked(monitor) {return monitor?.monitoringEnabled===true||monitor?.status==='STOPPING';}
export function cameraChangeNeedsStop(monitor,camera,body,operation) {
  if(!cameraChangesLocked(monitor))return false;
  if(operation==='create')return body.enabled!==false;
  if(operation==='delete')return camera?.enabled===true;
  return Boolean(body.connection||body.source_url!==undefined||(body.enabled!==undefined&&body.enabled!==camera?.enabled));
}
export function filterStreamStates(states,cameras) {
  const ids=new Set(cameras.filter(camera=>camera.configured).map(camera=>String(camera.id)));
  return Object.fromEntries(Object.entries(states).filter(([id])=>ids.has(id)));
}
