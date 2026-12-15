import { useEffect, useRef, useState } from 'react';
import { cameraSlots, getCameras, getMonitor, startMonitor, stopMonitor } from '../services/api.js';

export default function useMonitor(enabled) {
  const [snapshot, setSnapshot] = useState({ cameras: [], monitor: null, online:false, loading:true, error:'' });
  const [command, setCommand] = useState('');
  const [refreshing, setRefreshing] = useState(false);
  const [revision, setRevision] = useState(0);
  const [streamRevision, setStreamRevision] = useState(0);
  const [commandError, setCommandError] = useState('');
  const [framesFresh, setFramesFresh] = useState(false);
  const progress = useRef({session:null,seq:0,at:0});
  const commandController = useRef();
  const pending = useRef(false);
  useEffect(() => () => commandController.current?.abort(), []);

  useEffect(() => {
    if (!enabled || command) return;
    let disposed = false;
    let timer;
    const controller = new AbortController();
    async function poll() {
      try {
        const [cameras, monitor] = await Promise.all([getCameras(controller.signal),getMonitor(controller.signal)]);
        if (disposed) return;
        const now = Date.now();
        if (monitor.status !== 'RUNNING') progress.current = {session:monitor.sessionId,seq:0,at:0};
        else if (monitor.sessionId !== progress.current.session || monitor.frameSeq > progress.current.seq) progress.current = {session:monitor.sessionId,seq:monitor.frameSeq,at:now};
        const fresh = monitor.status === 'RUNNING' && monitor.frameSeq > 0 && now - progress.current.at < 8000 && !monitor.hasError && (monitor.rtspStatus === null || monitor.rtspStatus === 'OK') && (monitor.frameAgeMs === null || monitor.frameAgeMs < 8000);
        setFramesFresh(fresh);
        setSnapshot({ cameras, monitor, online:true, loading:false, error: monitor.hasError || monitor.status === 'ERROR' ? "El detector informó un error. Revisá el estado de las cámaras y volvé a intentar." : '' });
      } catch (error) {
        if (disposed) return;
        setFramesFresh(false);
        setSnapshot(previous => ({...previous,online:false,loading:false,error:error.message}));
      } finally {
        if (!disposed) {setRefreshing(false);timer=setTimeout(poll,2000);}
      }
    }
    poll();
    return () => {disposed=true;clearTimeout(timer);controller.abort();};
  }, [enabled, revision, command]);

  const refresh = () => {setRefreshing(true);setCommandError('');setRevision(value=>value+1);setStreamRevision(value=>value+1);};
  async function run(active) {
    if (pending.current) return;
    pending.current = true;
    setCommand(active ? 'start' : 'stop');
    setCommandError('');
    // Cancel old polling so a stale RUNNING response cannot remount a stopped stream.
    commandController.current = new AbortController();
    try {
      const result = await (active ? startMonitor : stopMonitor)(commandController.current.signal);
      const confirmed = result && ['STOPPED','STARTING','RUNNING','STOPPING','ERROR'].includes(result.status);
      if (!confirmed) throw new Error("La respuesta al comando de monitoreo es inesperada. Actualizá para consultar el estado actual.");
      if (commandController.current.signal.aborted) return;
      setSnapshot(previous=>({...previous,monitor:previous.monitor ? {...previous.monitor,status:result.status} : null}));
      if (!active) setFramesFresh(false);
    } catch (error) {
      if (!commandController.current.signal.aborted) setCommandError(error.message);
    } finally {
      if (!commandController.current.signal.aborted) {setCommand('');setRevision(value=>value+1);setStreamRevision(value=>value+1);}
      pending.current=false;
    }
  }
  const status = snapshot.online ? snapshot.monitor?.hasError ? 'ERROR' : snapshot.monitor?.status : snapshot.loading ? 'LOADING' : 'OFFLINE';
  const running = status === 'RUNNING';
  const busy = Boolean(command) || status === 'STARTING' || status === 'STOPPING';
  const slots = cameraSlots(snapshot.cameras).map(camera=>({...camera,connected:snapshot.online && framesFresh && camera.enabled && camera.streamSupported && snapshot.monitor?.cameraId === camera.id}));
  return { ...snapshot, cameras:slots, status, running, busy, command, refreshing, streamRevision, error:commandError || snapshot.error, refresh, start:()=>run(true), stop:()=>run(false), canStart:snapshot.online && status === 'STOPPED' && slots.some(camera=>camera.id === 1 && camera.enabled && camera.streamSupported), canStop:snapshot.online && ['RUNNING','STARTING','ERROR'].includes(status) };
}
