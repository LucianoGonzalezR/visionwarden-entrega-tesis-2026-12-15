// Camera capture may become ready after PATCH has already returned. Poll only
// the camera list during this short transition, never start/stop AI or a test.
export function createCameraReconnectWatcher({load,onUpdate,setTimer=setTimeout,clearTimer=clearTimeout,delay=2000,maxAttempts=15}) {
  let generation=0,timer=null,controller=null,disposed=false;
  function cancel(){generation++;if(timer!==null)clearTimer(timer);timer=null;controller?.abort();controller=null;}
  function start(id){
    cancel();if(disposed||!Number.isInteger(id))return;
    const version=generation;let attempts=0;
    const current=()=>!disposed&&version===generation;
    async function poll(){
      timer=null;if(!current())return;
      const requestController=new AbortController();controller=requestController;attempts++;
      try {
        const cameras=await load(requestController.signal);
        if(!current())return;
        onUpdate(cameras);
        const camera=cameras.find(row=>row.id===id);
        if(!camera||!camera.enabled||!camera.streamSupported||!camera.independentVideo||camera.videoAvailable)return;
      } catch {if(!current())return; /* The normal connection monitor handles outages. */}
      finally {if(controller===requestController)controller=null;}
      if(current()&&attempts<maxAttempts)timer=setTimer(poll,delay);
    }
    timer=setTimer(poll,delay);
  }
  return {start,cancel,dispose(){disposed=true;cancel();}};
}
