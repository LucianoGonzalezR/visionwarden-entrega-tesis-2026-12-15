import {useEffect,useRef,useState} from 'react';
import {createPortal} from 'react-dom';
import {Video,VideoOff,TriangleAlert,Maximize,X} from 'lucide-react';
import {cameraStreamUrl} from '../services/api.js';
import {waitForSnapshot} from '../services/snapshotRetry.js';

function MjpegFeed({camera,token,onState}) {
  const image=useRef();
  const [state,setState]=useState('connecting');
  useEffect(()=>{
    const element=image.current,controller=new AbortController();let disposed=false,timer,retry,decodeTimer,attempts=0,failed=false;
    const publish=value=>{if(!disposed){setState(value);onState?.(camera.id,value);}};
    const stopImage=()=>{clearTimeout(timer);clearInterval(decodeTimer);element.onload=null;element.onerror=null;element.removeAttribute('src');};
    async function open(){
      if(disposed)return;stopImage();failed=false;attempts++;publish('connecting');
      try {
        const result=await waitForSnapshot(camera.id,{signal:controller.signal});
        if(disposed)return;
        if(!result.available){publish(result.terminal?'blocked':'unavailable');return;}
        const error=()=>{
          if(disposed||failed)return;failed=true;stopImage();publish('unavailable');
          if(attempts<3)retry=setTimeout(open,2000);
        };
        const ready=()=>{if(!failed){clearTimeout(timer);publish('live');}};
        element.crossOrigin='use-credentials';element.onload=ready;element.onerror=error;element.src=cameraStreamUrl(camera.id,`${token}-${attempts}`);
        timer=setTimeout(error,10000);
        decodeTimer=setInterval(()=>{if(!failed&&element.naturalWidth>0)ready();},500);
      } catch {if(!disposed)publish('unavailable');}
    }
    open();
    return()=>{disposed=true;controller.abort();clearTimeout(retry);stopImage();onState?.(camera.id,'idle');};
  },[camera.id,token,onState]);
  return <><img ref={image} className={`stream mjpeg-stream ${state==='live'?'':'stream-hidden'}`} alt={`${camera.name} live feed`}/>{state!=='live'&&<div className="feed-placeholder"><VideoOff size={32} strokeWidth={1.2}/><span>{state==='connecting'?'CONNECTING TO CAMERA':'STREAM UNAVAILABLE · REFRESH TO RETRY'}</span></div>}</>;
}

export default function LiveCameraCard({camera,maintenance,backendOnline,streamToken,streamState,onStreamState,alert}) {
  const [expanded,setExpanded]=useState(false),dialog=useRef();
  const active=backendOnline&&!maintenance&&camera.configured&&camera.enabled&&camera.streamSupported&&camera.connected;
  const connected=active&&streamState==='live',canExpand=connected;
  useEffect(()=>{if(expanded&&!dialog.current.open)dialog.current.showModal();if(!expanded&&dialog.current.open){if(document.fullscreenElement===dialog.current)document.exitFullscreen().catch(()=>{});dialog.current.close();}},[expanded]);
  useEffect(()=>{if(!active)setExpanded(false);},[active]);
  const label=maintenance?'Paused':!backendOnline?'Offline':!camera.configured?'Not configured':!camera.enabled?'Disabled':!camera.streamSupported?'Video pending':connected?'Live video':['blocked','unavailable'].includes(streamState)?'Stream unavailable':camera.captureStatus==='ERROR'?'Capture error':camera.captureStatus==='CONNECTING'?'Connecting':'Reconnecting';
  const text=maintenance?'OPERATIONAL RESET · VIDEO PAUSED':!backendOnline?'BACKEND OFFLINE':!camera.configured?'CAMERA NOT CONFIGURED':!camera.enabled?'CAMERA DISABLED':!camera.streamSupported?'SAVED CAMERA · VIDEO NOT ENABLED BY BACKEND':camera.captureStatus==='ERROR'?'CAPTURE ERROR · OTHER CAMERAS CONTINUE':'CONNECTING / RECONNECTING TO CAMERA';
  const analysis=camera.analysisFailed?'ERROR':camera.analysisStatus;
  const aiLabel=({RUNNING:'AI active',STARTING:'AI starting',STOPPING:'AI stopping',ERROR:'AI error',STOPPED:'AI off',DISABLED:'AI disabled',UNKNOWN:'AI status pending'})[analysis]||'AI status pending';
  const observation=analysis==='RUNNING'?(camera.observationAvailable&&camera.peopleDetected!==null?`${camera.peopleDetected} ${camera.peopleDetected===1?'person':'people'}`:'Observation unavailable'):null;
  const feed=<><MjpegFeed camera={camera} token={streamToken} onState={onStreamState}/>{alert&&<span className="zoom-alert"><TriangleAlert size={16}/>Active fall event · Check Recent Events</span>}</>;
  return <><article className={`camera-card ${!camera.configured||!camera.enabled?'is-disabled':''} ${alert?'has-alert':''}`} aria-label={`${camera.name}, ${camera.location}, ${label}`}><header className="camera-header"><div className="camera-title"><span className={`dot ${connected?'green':'gray'}`}/><h2>{camera.name}</h2><span className="camera-location">{camera.location}</span></div><button className="camera-enlarge" aria-label={`Enlarge ${camera.name}`} disabled={!canExpand} onClick={()=>setExpanded(true)}><Maximize size={14}/></button><span className={`connection-badge ${connected?'connected':''}`}>{label}</span></header><div className={`camera-feed ${connected?'live':''}`} onDoubleClick={()=>{if(canExpand)setExpanded(true);}}>
    {active?expanded?<div className="feed-placeholder"><Video size={32}/><span>OPEN IN ENLARGED VIEW</span></div>:feed:<div className="feed-placeholder"><VideoOff size={32} strokeWidth={1.2}/><span>{text}</span></div>}
    <span className="corner top-left"/><span className="corner top-right"/><span className="corner bottom-left"/><span className="corner bottom-right"/><span className="camera-id">CAM-{String(camera.position).padStart(2,'0')}</span>
    {!maintenance&&camera.configured&&camera.enabled&&<div className="camera-ai-indicator"><span className={`detection-label ${analysis==='ERROR'?'alert-label':''}`}>{aiLabel}</span>{observation&&<span className="camera-observation">{observation}</span>}{analysis==='ERROR'&&<span className="camera-observation">Detection needs attention</span>}</div>}
  </div></article><dialog ref={dialog} className="camera-lightbox" aria-label={`${camera.name} enlarged view`} onCancel={e=>{e.preventDefault();setExpanded(false);}}><header className="lightbox-heading"><div><h2>{camera.name}</h2><p>{camera.location} · Video {streamState==='live'?'live':'connecting'} · {aiLabel}</p></div><button className="icon-button" aria-label="Full screen camera" onClick={()=>dialog.current.requestFullscreen?.().catch(()=>{})}><Maximize size={18}/></button><button className="icon-button" aria-label="Close enlarged camera" onClick={()=>setExpanded(false)}><X size={20}/></button></header><div className="lightbox-feed">{expanded&&active&&createPortal(feed,dialog.current.querySelector('.lightbox-feed'))}</div></dialog></>;
}
