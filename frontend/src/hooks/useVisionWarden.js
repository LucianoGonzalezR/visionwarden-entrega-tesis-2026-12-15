import { useEffect, useRef, useState } from 'react';
import * as api from '../services/api.js';
import {validNotificationEmail} from '../data/detectionSettings.js';
import {createCameraReconnectWatcher} from '../services/cameraReconnect.js';
import {createResetRunner,clearedOperationalData} from '../services/operationalReset.js';
import {attachCameraAnalysis,cameraChangeNeedsStop} from '../data/multicamera.js';
import {prepareSession,renewSession,subscribeSession,createWsPolicyBudget} from '../services/session.js';
import {reconcileEvents,reconcileLiveWindow} from '../data/retention.js';

export function mergeEvents(previous, incoming) {
  const records = new Map(previous.map(event => [event.id,event]));
  incoming.forEach(event => {
    const previous=records.get(event.id);
    const older=previous&&Date.parse(previous.statusUpdatedAt)>Date.parse(event.statusUpdatedAt);
    const current={...event,resolvedAt:event.resolvedAt||previous?.resolvedAt||null};
    records.set(event.id,older?{...current,status:previous.status,statusSource:previous.statusSource,statusUpdatedAt:previous.statusUpdatedAt,acknowledgedAt:event.acknowledgedAt||previous.acknowledgedAt}:current);
  });
  return [...records.values()].sort((a,b)=>b.id-a.id);
}

export function createFallbackGate(interval=25000) {
  let last=-Infinity;
  return (now=Date.now())=>{if(now-last<interval)return false;last=now;return true;};
}

// One owner for HTTP, WebSocket and reconnection. Pages receive this shared state.
export default function useVisionWarden() {
  const [data,setData] = useState({cameras:[],monitor:null,events:[],preferences:{only_alerts:false,last_cleared_event_id:0,show_keypoints:true},settings:{notification_email:''},summary:{},capabilities:{manualStatus:false,poseSkeleton:false},online:false,loading:true});
  const [error,setError] = useState('');
  const [busy,setBusy] = useState(false);
  const [socketConnected,setSocketConnected] = useState(false);
  const [sessionReady,setSessionReady]=useState(false),[sessionEpoch,setSessionEpoch]=useState(0);
  const wsPolicy=useRef(createWsPolicyBudget());
  const [maintenance,setMaintenance]=useState({phase:'idle',locked:false,result:null});
  const [connectionEpoch,setConnectionEpoch]=useState(0),[resetEpoch,setResetEpoch]=useState(0);
  const maintenanceLock=useRef(false),resetRunner=useRef(createResetRunner()),resetController=useRef(),checkController=useRef();
  const sync = useRef(async()=>{});
  const mutation = useRef(false);
  const mutationController = useRef();
  const mounted = useRef(false);
  const cameraReconnect = useRef();
  const cameraConfiguration=useRef(data.cameras),cameraGeneration=useRef(0);
  cameraConfiguration.current=data.cameras;
  useEffect(()=>subscribeSession(state=>{
    setSessionReady(state.ready);
    if(state.ready)setSessionEpoch(state.version);
    else {setSocketConnected(false);setData(previous=>({...previous,online:false,loading:true,events:[],monitor:previous.monitor?{...previous.monitor,cameras:(previous.monitor.cameras||[]).map(worker=>({...worker,observationAvailable:false,peopleDetected:null,tracks:[]}))}:null}));}
  }),[]);
  useEffect(()=>{
    mounted.current=true;
    if(maintenanceLock.current)return()=>{mounted.current=false;};
    let disposed=false, socket, pollTimer, captureTimer, reconnectTimer, attempt=0, inFlight, queued=false, wsVersion=0, capabilities,liveWindow=[];
    const controller=new AbortController();
    const allowFallback=createFallbackGate();
    const watcher=createCameraReconnectWatcher({load:api.getCameras,onUpdate:cameras=>{if(!disposed&&!maintenanceLock.current)setData(previous=>({...previous,cameras}));}});
    cameraReconnect.current=watcher;
    async function refresh() {
      if(disposed||maintenanceLock.current) return;
      if(inFlight) {queued=true;await inFlight;return;}
      const version=wsVersion;
      const cameraVersion=cameraGeneration.current;
      inFlight=(async()=>{
        try {
          const [cameras,overview,history,available,preferences,settings,retention]=await Promise.all([api.getCameras(controller.signal),api.getOverview(controller.signal),api.getEventSnapshot(controller.signal),capabilities ? Promise.resolve(capabilities) : api.getCapabilities(controller.signal),api.getPreferences(controller.signal),api.request('/api/settings',{signal:controller.signal}),api.getRetention(controller.signal)]);
          capabilities=available;
          const monitor=api.normalizeMonitor(overview.monitoring);
          if(disposed||maintenanceLock.current) return;

          setData(previous=>({...previous,...(cameraVersion===cameraGeneration.current?{cameras}:{}),settings,retention,preferences:{...preferences,show_keypoints:typeof preferences.show_keypoints==='boolean'?preferences.show_keypoints:true},capabilities:{...available,poseSkeleton:available.poseSkeleton&&typeof preferences.show_keypoints==='boolean'},online:true,loading:false,...(version===wsVersion ? {monitor,summary:overview.events,...(history.events?{events:reconcileEvents(previous.events,history.events,mergeEvents)}:{})} : history.events?{events:reconcileEvents(previous.events,mergeEvents(history.events,liveWindow),mergeEvents)}:{})}));
          setError(history.error);
        } catch(e) {if(!disposed&&!maintenanceLock.current){setError(e.message);setData(previous=>({...previous,online:false,loading:false}));}}
      })();
      await inFlight;inFlight=null;
      if(queued&&!disposed){queued=false;await refresh();}
    }
    sync.current=refresh;
    async function poll() {await refresh();if(!disposed&&!maintenanceLock.current) pollTimer=setTimeout(poll,25000);}
    async function pollCapture(){
      if(disposed||maintenanceLock.current)return;
      if(!mutation.current&&cameraConfiguration.current.some(camera=>camera.enabled)){
        const version=cameraGeneration.current;
        try {const cameras=await api.getCameras(controller.signal);if(!disposed&&!maintenanceLock.current&&!mutation.current&&version===cameraGeneration.current)setData(previous=>({...previous,cameras}));}
        catch { /* Freshness expires per card; the normal poll owns connection errors. */ }
      }
      if(!disposed&&!maintenanceLock.current)captureTimer=setTimeout(pollCapture,1500);
    }
    async function connect() {
      if(disposed||maintenanceLock.current) return;
      try {await prepareSession(controller.signal);}catch(error){if(!disposed&&!maintenanceLock.current)setError(error.message);return;}
      if(disposed||maintenanceLock.current)return;
      socket=new WebSocket(api.liveSocketUrl());
      socket.onopen=()=>{if(disposed||maintenanceLock.current)return;capabilities=undefined;setSocketConnected(true);refresh();};
      socket.onmessage=event=>{
        if(disposed||maintenanceLock.current)return;
        try {
          const payload=JSON.parse(event.data);
          if(payload.type!=='update')return;
          const monitor=api.normalizeMonitor(payload.monitoring);
          const history=api.eventSnapshot(payload.events);
          if(history.events)liveWindow=history.events;
          wsPolicy.current.healthy();
          attempt=0;
          wsVersion++;

          setData(previous=>({...previous,monitor,...(history.events?{events:reconcileLiveWindow(previous.events,history.events,mergeEvents)}:{}),summary:payload.summary,online:true}));
          setError(history.error);
        } catch {setError('A live update could not be read. Checking the backend periodically.');if(allowFallback())refresh();}
      };
      socket.onclose=event=>{if(disposed||maintenanceLock.current)return;setSocketConnected(false);setData(previous=>({...previous,monitor:previous.monitor?{...previous.monitor,cameras:(previous.monitor.cameras||[]).map(worker=>({...worker,observationAvailable:false,peopleDetected:null,tracks:[]}))}:null}));
        if(event.code===1008){
          if(!wsPolicy.current.take()){setError('WebSocket authorization failed. Check the authorized frontend origin.');return;}
          renewSession(controller.signal).catch(error=>{if(!disposed&&!maintenanceLock.current)setError(error.message);});return;
        }
        if(attempt>=5){setError('Live updates could not reconnect. Check the local address and cookies, then use Refresh Cameras.');return;}
        reconnectTimer=setTimeout(connect,Math.min(30000,1000*2**attempt++));
      };
      socket.onerror=()=>socket.close();
    }
    poll();connect();
    captureTimer=setTimeout(pollCapture,1500);
    return ()=>{disposed=true;mounted.current=false;watcher.dispose();clearTimeout(pollTimer);clearTimeout(captureTimer);clearTimeout(reconnectTimer);controller.abort();if(socket){socket.onopen=socket.onmessage=socket.onerror=socket.onclose=null;socket.close();}};
  },[connectionEpoch,sessionEpoch]);
  useEffect(()=>()=>{mutationController.current?.abort();resetController.current?.abort();checkController.current?.abort();},[]);
  async function mutate(action) {
    if(maintenanceLock.current)throw new Error('Las acciones están bloqueadas durante el restablecimiento de datos operativos.');
    if(mutation.current) throw new Error('Another change is still being saved.');
    mutation.current=true;setBusy(true);setError('');
    const controller=new AbortController();mutationController.current=controller;
    try {const result=await action(controller.signal);await sync.current();return result;}
    catch(e){if(mounted.current)setError(e.message);throw e;}
    finally {mutation.current=false;if(mounted.current)setBusy(false);}
  }
  const status=maintenance.locked?'MAINTENANCE':data.online ? data.monitor?.status || 'LOADING' : data.loading ? 'LOADING' : 'OFFLINE';
  const cameras=api.cameraSlots(data.cameras).map(camera=>attachCameraAnalysis(camera,data.monitor,{online:data.online&&sessionReady,locked:maintenance.locked}));
  async function eventAction(id,action){
    try {return await mutate(action);}catch(error){
      if(error.status!==404)throw error;
      if(mounted.current)setData(previous=>({...previous,events:previous.events.filter(event=>event.id!==id)}));
      await sync.current();throw new api.ApiError('Este caso ya no está disponible. Se actualizó el historial.',404,'EVENT_UNAVAILABLE');
    }
  }
  async function inspectEvent(id,signal){
    try {const event=await api.getEventDetail(id,signal);if(mounted.current)setData(previous=>({...previous,events:mergeEvents(previous.events,[event])}));return event;}
    catch(error){if(error.status!==404)throw error;if(mounted.current)setData(previous=>({...previous,events:previous.events.filter(event=>event.id!==id)}));await sync.current();throw new api.ApiError('Este caso ya no está disponible. Se actualizó el historial.',404,'EVENT_UNAVAILABLE');}
  }
  async function resetOperations(confirmed){
    if(mutation.current||checkController.current)return null;
    if(resetRunner.current.running||!confirmed)return null;
    const controller=new AbortController();resetController.current=controller;
    const result=await resetRunner.current.confirm(confirmed,{signal:controller.signal,onBegin:()=>{
      maintenanceLock.current=true;cameraReconnect.current?.cancel();setSocketConnected(false);setError('');
      setMaintenance({phase:'pending',locked:true,result:null});setConnectionEpoch(value=>value+1);
    }});
    if(!result||!mounted.current)return result;
    if(result.kind==='success'){
      setData(clearedOperationalData());setResetEpoch(value=>value+1);
      maintenanceLock.current=false;setMaintenance({phase:'complete',locked:false,result});setConnectionEpoch(value=>value+1);
    } else setMaintenance({phase:'review',locked:true,result});
    return result;
  }
  async function checkResetState(){
    if(resetRunner.current.running||mutation.current||checkController.current)return false;
    const controller=new AbortController();checkController.current=controller;
    setMaintenance(previous=>({...previous,phase:'checking'}));
    try {
      const [cameras,events,settings,preferences,monitor,overview]=await Promise.all([api.getCameras(controller.signal),api.getEvents(controller.signal),api.request('/api/settings',{signal:controller.signal}),api.getPreferences(controller.signal),api.getMonitor(controller.signal),api.getOverview(controller.signal)]);
      if(!mounted.current)return false;
      setData({...clearedOperationalData(),cameras,events,settings,preferences,monitor,summary:overview.events,loading:false});
      setResetEpoch(value=>value+1);maintenanceLock.current=false;
      setMaintenance(previous=>({...previous,phase:'review',locked:false,checkMessage:'El backend vuelve a responder. Esta comprobación no confirma que todas las categorías del restablecimiento se hayan completado.'}));
      setConnectionEpoch(value=>value+1);return true;
    } catch {
      if(mounted.current)setMaintenance(previous=>({...previous,phase:'review',checkMessage:'El backend sigue ocupado o no está disponible. No se reenvió el restablecimiento.'}));
      return false;
    } finally {checkController.current=null;}
  }
  return {...data,cameras,status,busy:busy||maintenance.locked,mutating:busy,maintenance,resetEpoch,sessionReady,sessionEpoch,error,socketConnected,inspectEvent,resolveCase:id=>eventAction(id,async signal=>{const event=await api.resolveEvent(id,signal);if(mounted.current)setData(previous=>({...previous,events:mergeEvents(previous.events,[event])}));return event;}),resetOperations,checkResetState,refresh:async()=>{if(maintenanceLock.current)return;wsPolicy.current.healthy();setConnectionEpoch(value=>value+1);await sync.current();},mutate,
    start:()=>mutate(api.startMonitor),stop:()=>mutate(api.stopMonitor),
    acknowledge:id=>eventAction(id,signal=>api.acknowledgeEvent(id,signal)),
    changeStatus:(id,state)=>{
      if(!data.capabilities.manualStatus)return Promise.reject(new Error('Manual state changes require a backend update.'));
      return eventAction(id,async signal=>{const updated=await api.changeEventStatus(id,state,signal);if(mounted.current)setData(previous=>({...previous,events:mergeEvents(previous.events,[updated])}));return updated;});
    },
    showSkeleton:value=>{
      if(!data.capabilities.poseSkeleton)return Promise.reject(new Error('Skeleton visibility requires a backend update.'));
      return mutate(async signal=>{const preferences=await api.savePosePreference(value,signal);if(mounted.current)setData(previous=>({...previous,preferences:{...previous.preferences,...preferences}}));return preferences;});
    },
    clear:()=>mutate(api.clearQuickView),
    onlyAlerts:value=>mutate(signal=>api.savePreferences({only_alerts:value},signal)),
    saveEmail:value=>mutate(signal=>api.saveSettings({notification_email:value},signal)),
    saveDetection:changes=>{
      if(changes.notification_email!==undefined&&!validNotificationEmail(changes.notification_email))return Promise.reject(new Error('Enter a valid email address, e.g. name@example.com.'));
      if(changes.show_keypoints!==undefined&&!data.capabilities.poseSkeleton)return Promise.reject(new Error('Skeleton visibility requires a backend update.'));
      return mutate(async signal=>{
        let emailSaved=false;
        try {
          if(changes.notification_email!==undefined){
            const email=changes.notification_email.trim();
            await api.saveSettings({notification_email:email},signal);
            const settings=await api.request('/api/settings',{signal});
            if(settings.notification_email!==email)throw new Error('The backend did not confirm the email setting.');
            emailSaved=true;
            if(mounted.current)setData(previous=>({...previous,settings}));
          }
          if(changes.show_keypoints!==undefined){
            const preferences=await api.savePosePreference(changes.show_keypoints,signal);
            if(mounted.current)setData(previous=>({...previous,preferences:{...previous.preferences,...preferences}}));
          }
        } catch(error) {
          if(emailSaved)throw new Error('Email saved, but the skeleton preference could not be saved. Please retry.');
          throw error;
        }
      });
    },
    create:async body=>{
      if(cameraChangeNeedsStop(data.monitor,null,body,'create'))throw new Error('Stop global AI before adding an enabled camera. You can add it disabled.');
      cameraGeneration.current++;
      cameraReconnect.current?.cancel();
      const result=await mutate(signal=>api.createCamera(body,signal));
      if(mounted.current&&body.enabled!==false)cameraReconnect.current?.start(result?.id);
      return result;
    },
    update:async(id,body)=>{
      if(cameraChangeNeedsStop(data.monitor,data.cameras.find(camera=>camera.id===id),body,'update'))throw new Error('Stop global AI before changing connection or camera enablement.');
      cameraGeneration.current++;
      cameraReconnect.current?.cancel();
      const result=await mutate(signal=>api.updateCamera(id,body,signal));
      if(mounted.current&&(body.enabled===true||body.connection)&&body.enabled!==false)cameraReconnect.current?.start(id);
      return result;
    },
    remove:id=>{if(cameraChangeNeedsStop(data.monitor,data.cameras.find(camera=>camera.id===id),{},'delete'))return Promise.reject(new Error('Stop global AI before deleting an enabled camera.'));cameraGeneration.current++;cameraReconnect.current?.cancel();return mutate(signal=>api.deleteCamera(id,signal));}};
}
