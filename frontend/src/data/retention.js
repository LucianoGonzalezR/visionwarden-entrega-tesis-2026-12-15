export const RETENTION_DAYS=60;
export const RETENTION_NOTICE='Los casos cerrados se eliminan a los 60 días desde la detección. Los casos pendientes se conservan hasta cerrarlos.';
export const oldCaseAtClosure=(event,now=Date.now())=>Number.isFinite(Date.parse(event.detectedAt))&&now-Date.parse(event.detectedAt)>=RETENTION_DAYS*86400000;
export function reconcileEvents(previous,incoming,merge){
  const ids=new Set(incoming.map(row=>row.id));
  return merge(previous.filter(row=>ids.has(row.id)),incoming);
}
export function reconcileLiveWindow(previous,incoming,merge,limit=20){
  if(incoming.length<limit)return reconcileEvents(previous,incoming,merge);
  const floor=Math.min(...incoming.map(row=>row.id)),ids=new Set(incoming.map(row=>row.id));
  return merge(previous.filter(row=>row.id<floor||ids.has(row.id)),incoming);
}
