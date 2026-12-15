import {request} from './api.js';
export const RESET_TIMEOUT=120000;
export const RESET_CONFIRMATION='RESET_OPERATIONAL_DATA';
export const resetCategories={resources:'Video y monitoreo',paths:'Ámbito de archivos',database:'Cámaras, eventos y configuración',credentials:'Credenciales RTSP de Windows',logs:'Logs operativos',backups:'Respaldos operativos',database_files:'Archivos auxiliares de SQLite'};
const messages={
  RESET_BUSY:'Ya hay un restablecimiento ejecutándose.',
  REQUESTS_BUSY:'Hay solicitudes o tareas que todavía no terminaron.',
  RESOURCES_BUSY:'Video o monitoreo todavía mantienen recursos abiertos.',
  UNSAFE_OPERATIONAL_PATH:'No se pudo verificar que los archivos pertenezcan al ámbito permitido.',
  DATABASE_RESET_FAILED:'No se pudo completar el restablecimiento de la base de datos.',
  CREDENTIAL_CLEANUP_PENDING:'Quedan credenciales RTSP por eliminar.',
  FILE_CLEANUP_PENDING:'Quedan archivos operativos por eliminar.',
  DATABASE_FILES_PENDING:'Quedan archivos auxiliares de SQLite por liberar.',
};
const codeMessage=code=>typeof code==='string'&&Object.hasOwn(messages,code)?messages[code]:null;
export function normalizeResetResult(status,body) {
  const categories=Object.entries(resetCategories).map(([key,label])=>{
    const row=body?.categories?.[key];
    return {key,label,ok:row?.ok===true,evaluated:typeof row?.ok==='boolean',pendingCount:Number.isInteger(row?.pending_count)&&row.pending_count>=0?row.pending_count:null,message:row?.ok===true?'Completado':codeMessage(row?.error_code)||(row?'No se confirmó que esta categoría esté completa.':'No evaluado; no se considera completado.')};
  });
  const busy=status===409&&(body?.categories?.resources?.error_code==='RESET_BUSY'||body?.error_code==='RESET_BUSY'||body?.detail?.error_code==='RESET_BUSY'||body?.detail==='RESET_BUSY');
  if(busy)return {kind:'busy',retryRequired:body?.retry_required===true,categories,message:messages.RESET_BUSY};
  if(status===200&&body?.complete===true)return {kind:'success',retryRequired:false,categories,message:'Datos operativos restablecidos. Configurá nuevamente tus cámaras.'};
  if(body?.complete===false)return {kind:'partial',retryRequired:body.retry_required===true,categories,message:'El restablecimiento no se completó. Revisá los resultados antes de continuar.'};
  return {kind:'uncertain',retryRequired:false,categories:[],message:'No se recibió una confirmación válida. El servidor podría seguir ejecutando el restablecimiento.'};
}
export async function resetOperationalData(signal) {
  const response=await request('/api/maintenance/reset',{method:'POST',body:{confirmation:RESET_CONFIRMATION},signal,timeoutMs:RESET_TIMEOUT,acceptedStatuses:[409,503],returnResponse:true});
  return normalizeResetResult(response.status,response.body);
}
// Confirmation and duplicate suppression are shared by the UI and HTTP tests.
export function createResetRunner(perform=resetOperationalData) {
  let running=false;
  return {get running(){return running;},async confirm(confirmed,{signal,onBegin=()=>{}}={}){
    if(!confirmed||running)return null;
    running=true;
    try {onBegin();return await perform(signal);}
    catch(error){return {kind:'uncertain',retryRequired:false,categories:[],message:error?.code==='TIMEOUT'?'Se agotó el tiempo de espera. El servidor podría seguir ejecutando el restablecimiento. No se canceló ni se reenviará automáticamente.':'No se recibió una confirmación del servidor. El restablecimiento podría seguir ejecutándose. No se reenviará automáticamente.'};}
    finally {running=false;}
  }};
}
export function clearedOperationalData() {
  return {cameras:[],monitor:{status:'STOPPED',cameraId:null,sessionId:null,frameSeq:0,hasError:false,rtspStatus:null,frameAgeMs:null},events:[],preferences:{only_alerts:false,last_cleared_event_id:0,show_keypoints:true},settings:{notification_email:null,sensitivity:'HIGH'},summary:{total_events:0,unacknowledged:0},capabilities:{manualStatus:false,poseSkeleton:false},online:true,loading:true};
}
