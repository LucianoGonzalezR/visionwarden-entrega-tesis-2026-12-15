import {eventStateValues,normalizeEventState} from '../data/eventStates.js';
import {publicCameraDetail,confirmsConnection} from '../data/rtspConnection.js';
import {normalizeWorkers} from '../data/multicamera.js';
import {API_BASE,authorizedFetch} from './session.js';
import {ApiError} from './errors.js';
export {ApiError} from './errors.js';
const baseUrl = API_BASE;
export const DEMO_MODE = import.meta.env?.VITE_DEMO_MODE === 'true';

export async function request(path, { method = 'GET', signal, body, timeoutMs = 8000, acceptedStatuses = [], returnResponse = false } = {}) {
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal?.addEventListener('abort', abort, { once: true });
  if (signal?.aborted) controller.abort();
  let timedOut=false;
  const timer = setTimeout(()=>{timedOut=true;abort();}, timeoutMs);
  try {
    const response = await authorizedFetch(path, { method, signal: controller.signal, cache: 'no-store', headers: { Accept: 'application/json', ...(body === undefined ? {} : {'Content-Type':'application/json'}) }, ...(body === undefined ? {} : {body:JSON.stringify(body)}) });
    // Do not expose backend exception text or camera credentials in the UI.
    if (!response.ok&&!acceptedStatuses.includes(response.status)) throw new ApiError(`La solicitud al servicio local falló (HTTP ${response.status}).`, response.status);
    if (response.status === 204) return null;
    try { const result=await response.json();return returnResponse?{status:response.status,body:result}:result; }
    catch { throw new ApiError("El servicio local devolvió una respuesta inválida."); }
  } catch (error) {
    if (signal?.aborted) throw error;
    if (timedOut) throw new ApiError("Se agotó el tiempo de espera de la solicitud.",null,'TIMEOUT');
    if (error instanceof ApiError) throw error;
    throw new ApiError("No se pudo conectar con el servicio local. Volvé a abrir VisionWarden.",null,'CONNECTION_LOST');
  } finally {
    clearTimeout(timer);
    signal?.removeEventListener('abort', abort);
  }
}

export function normalizeCameras(payload) {
  if (!Array.isArray(payload)) throw new ApiError("La respuesta de cámaras tiene un formato inesperado.");
  const positions = new Set();
  return payload.map(camera => {
    if (!Number.isInteger(camera.id) || camera.id < 1 || !Number.isInteger(camera.position) || camera.position < 1 || camera.position > 4 || positions.has(camera.position) || typeof camera.name !== 'string' || typeof camera.location !== 'string' || ![true,false,0,1].includes(camera.enabled) || typeof camera.stream_supported !== 'boolean' || typeof camera.runtime_status !== 'string') {
      throw new ApiError("Los datos recibidos de las cámaras son inesperados.");
    }
    positions.add(camera.position);
    // Whitelist public fields. Never keep source_url/RTSP credentials in React state.
    return { id: camera.id, position: camera.position, name: camera.name, location: camera.location, enabled: Boolean(camera.enabled), configured: true, streamSupported: camera.stream_supported, runtimeStatus: camera.runtime_status, analysisStatus:typeof camera.analysis_status==='string'?camera.analysis_status:camera.runtime_status,analysisFailed:Boolean(camera.analysis_error),captureStatus:typeof camera.capture_status==='string'?camera.capture_status:'UNKNOWN',frameAgeMs:Number.isFinite(camera.frame_age_ms)&&camera.frame_age_ms>=0?camera.frame_age_ms:null,captureFrameSeq:Number.isInteger(camera.capture_frame_seq)?camera.capture_frame_seq:null,videoCheckedAt:Date.now(), independentVideo: typeof camera.video_available === 'boolean', videoAvailable: camera.video_available === true };
  });
}

const monitorStates = ['STOPPED', 'STARTING', 'RUNNING', 'STOPPING', 'ERROR'];
export function normalizeMonitor(payload) {
  const multi=Array.isArray(payload?.cameras);
  if (!payload || !monitorStates.includes(payload.status) || (!multi&&!(Number.isInteger(payload.camera_id) || (payload.camera_id===null&&['STOPPED','ERROR'].includes(payload.status)))) || ((!multi||payload.frame_seq!==undefined)&&(!Number.isInteger(payload.frame_seq)||payload.frame_seq<0)) || !(payload.session_id===undefined||payload.session_id === null || typeof payload.session_id === 'string')) {
    throw new ApiError("La respuesta del estado de monitoreo es inesperada.");
  }
  const cameras=multi?normalizeWorkers(payload.cameras):[];
  return { status: payload.status,monitoringEnabled:typeof payload.monitoring_enabled==='boolean'?payload.monitoring_enabled:['RUNNING','STARTING','ERROR'].includes(payload.status),cameras,runningCameras:Number.isInteger(payload.running_cameras)?payload.running_cameras:cameras.filter(row=>row.status==='RUNNING').length,failedCameras:Math.max(Number.isInteger(payload.failed_cameras)?payload.failed_cameras:0,cameras.filter(row=>row.status==='ERROR').length), cameraId: payload.camera_id??null, sessionId: payload.session_id??null, frameSeq: payload.frame_seq??0, hasError: Boolean(payload.error), rtspStatus: payload.metrics?.rtsp_status ?? null, frameAgeMs: payload.metrics?.decoded_frame_age_ms ?? null };
}

export const getCameras = async signal => normalizeCameras(await request('/api/cameras', { signal }));
export const getMonitor = async signal => normalizeMonitor(await request('/api/monitor/status', { signal }));
export const startMonitor = signal => request('/api/monitor/start', { method: 'POST', signal });
export const stopMonitor = signal => request('/api/monitor/stop', { method: 'POST', signal });
export const cameraStreamUrl = (id, token) => `${baseUrl}/api/cameras/${id}/stream.mjpg?view=${encodeURIComponent(token)}`;
export const cameraSnapshotUrl = id => `${baseUrl}/api/cameras/${id}/snapshot.jpg`;
export async function probeCameraSnapshot(id,signal) {
  const controller=new AbortController(),abort=()=>controller.abort();signal?.addEventListener('abort',abort,{once:true});if(signal?.aborted)abort();
  const timer=setTimeout(abort,8000);
  try {
    const response=await authorizedFetch(`/api/cameras/${id}/snapshot.jpg`,{signal:controller.signal,cache:'no-store',headers:{Accept:'image/jpeg'}});
    const status=response.status;
    // Consume/cancel the body rather than opening an additional continuous stream.
    await response.body?.cancel?.();
    return {status,available:status===200,terminal:status===404||status===409};
  } catch(error) {if(signal?.aborted)throw error;return {status:null,available:false,terminal:false};}
  finally {clearTimeout(timer);signal?.removeEventListener('abort',abort);}
}
export const liveSocketUrl = () => { const url = new URL(`${baseUrl}/ws/live`, window.location.href); url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'; return url.href; };
export function normalizeEvents(payload) {
  if (!Array.isArray(payload)) throw new ApiError("La respuesta de eventos es inesperada.");
  return payload.map(row => {
    const status=normalizeEventState(row.status);
    if (!Number.isInteger(row.id) || !(row.camera_id===null||Number.isInteger(row.camera_id)) || !eventStateValues.includes(status) || !Number.isFinite(Date.parse(row.detected_at))) throw new ApiError("Los datos recibidos del evento son inesperados.");
    return {id:row.id,cameraId:row.camera_id,detectedAt:row.detected_at,status,statusSource:row.status_source || null,statusUpdatedAt:row.status_updated_at || null,confidence:typeof row.confidence === 'number' ? row.confidence*100 : null,acknowledgedAt:row.acknowledged_at || null,resolvedAt:row.resolved_at || null,duration:row.duration_seconds ?? null};
  });
}
export const getEvents = async signal => normalizeEvents(await request('/api/events?limit=1000',{signal}));
// A history problem is not proof that the camera configuration backend is offline.
export function eventSnapshot(payload) {
  try {return {events:normalizeEvents(payload),error:''};}
  catch {return {events:null,error:"No se pudo leer el historial. La configuración de cámaras sigue disponible."};}
}
export async function getEventSnapshot(signal) {
  try {return eventSnapshot(await request('/api/events?limit=1000',{signal}));}
  catch(error) {if(signal?.aborted)throw error;return {events:null,error:"No se pudo cargar el historial. La configuración de cámaras sigue disponible."};}
}
export const getOverview = signal => request('/api/overview',{signal});
export const acknowledgeEvent = (id,signal) => request(`/api/events/${id}/acknowledge`,{method:'POST',signal});
export async function getEventDetail(id,signal) {
  const event=normalizeEvents([await request(`/api/events/${id}`,{signal})])[0];
  if(event.id!==id)throw new ApiError("El servicio local devolvió un caso diferente.");
  return event;
}
export async function resolveEvent(id,signal) {
  const result=await request(`/api/events/${id}/resolve`,{method:'POST',signal});
  if(result?.id!==id||!Number.isFinite(Date.parse(result.resolved_at)))throw new ApiError("El servicio local no confirmó el cierre del caso.");
  return normalizeEvents([result])[0];
}
export async function getRetention(signal) {
  try {
    const row=await request('/api/maintenance/retention',{signal});
    return {available:row?.event_retention_days===60&&row?.event_age_from==='detected_at'&&row?.preserve_unresolved===true,pending:row?.error_code==='RETENTION_CLEANUP_PENDING'};
  } catch(error){if(signal?.aborted)throw error;return {available:false,pending:false};}
}
// Enable manual changes only when the backend advertises the agreed contract.
export async function getCapabilities(signal) {
  try {
    const spec=await request('/openapi.json',{signal});
    const operation=Object.entries(spec.paths||{}).find(([path])=>/^\/api\/events\/\{[^}]+\}\/status$/.test(path))?.[1]?.patch;
    const resolve=schema=>schema?.$ref?.startsWith('#/components/schemas/')?spec.components?.schemas?.[schema.$ref.split('/').pop()]:schema;
    const schema=resolve(operation?.requestBody?.content?.['application/json']?.schema);
    const status=resolve(schema?.properties?.status);
    const values=status?.enum || status?.anyOf?.map(resolve).find(value=>value?.enum)?.enum;
    const preferences=resolve(spec.paths?.['/api/preferences']?.patch?.requestBody?.content?.['application/json']?.schema);
    return {manualStatus:Boolean(values&&eventStateValues.every(value=>values.includes(value))),poseSkeleton:Boolean(preferences?.properties?.show_keypoints)};
  } catch(error) {if(signal?.aborted)throw error;return {manualStatus:false,poseSkeleton:false};}
}
export async function changeEventStatus(id,status,signal) {
  if(!eventStateValues.includes(status))throw new ApiError("El estado del evento no es válido.");
  const result=await request(`/api/events/${id}/status`,{method:'PATCH',body:{status},signal});
  if(result?.id!==id||result?.status!==status||result?.status_source!=='MANUAL'||!Number.isFinite(Date.parse(result.status_updated_at)))throw new ApiError("El servicio local no confirmó el cambio manual de estado.");
  return normalizeEvents([result])[0];
}
export const getPreferences=signal=>request('/api/preferences',{signal});
export async function savePosePreference(value,signal) {
  await savePreferences({show_keypoints:value},signal);
  const preferences=await getPreferences(signal);
  if(preferences.show_keypoints!==value)throw new ApiError("El servicio local no confirmó la preferencia del esqueleto.");
  return preferences;
}
export const savePreferences = (body,signal) => request('/api/preferences',{method:'PATCH',body,signal});
export const clearQuickView = signal => request('/api/preferences/clear-quick-view',{method:'POST',signal});
export const saveSettings = (body,signal) => request('/api/settings',{method:'PATCH',body,signal});
export const getCamera = async (id,signal) => publicCameraDetail(await request(`/api/cameras/${id}`,{signal}));
async function cameraWrite(path,method,body,signal) {
  const result=await request(path,{method,body,signal});
  if(body.connection) {
    const detail=result&&publicCameraDetail(result);
    if(!detail||!Number.isInteger(detail.id)||!confirmsConnection(detail,body.connection))throw new ApiError("El servicio local no confirmó la conexión guardada. Actualizá la configuración de cámaras antes de reintentar.");
    return detail;
  }
  return result?publicCameraDetail(result):result;
}
export const createCamera = (body,signal) => cameraWrite('/api/cameras','POST',body,signal);
export const updateCamera = (id,body,signal) => cameraWrite(`/api/cameras/${id}`,'PATCH',body,signal);
export const deleteCamera = (id,signal) => request(`/api/cameras/${id}`,{method:'DELETE',signal});

export function cameraSlots(cameras) {
  return Array.from({length: 4}, (_, index) => cameras.find(camera => camera.position === index + 1) || { id: `empty-${index + 1}`, position:index + 1, name:`Cámara ${index + 1}`, location:"Sin configurar", enabled:false, configured:false, streamSupported:false });
}
