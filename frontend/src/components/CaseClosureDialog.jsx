import {useEffect,useRef,useState} from 'react';
import {Archive,TriangleAlert} from 'lucide-react';
import {oldCaseAtClosure} from '../data/retention.js';
import {cameraName,eventTime} from './LiveEvents.jsx';
export default function CaseClosureDialog({event,cameras,busy,onClose,onConfirm}) {
  const dialog=useRef(),sending=useRef(false);
  const [pending,setPending]=useState(false);
  useEffect(()=>{if(event&&!dialog.current.open)dialog.current.showModal();if(!event&&dialog.current.open)dialog.current.close();},[event]);
  async function confirm(){if(!event||event.resolvedAt||busy||sending.current)return;sending.current=true;setPending(true);try{if(await onConfirm(event.id))onClose();}finally{sending.current=false;setPending(false);}}
  return <dialog ref={dialog} className="case-closure-dialog" aria-labelledby="case-closure-title" onCancel={e=>{e.preventDefault();if(!pending)onClose();}}><header><Archive size={25}/><div><h2 id="case-closure-title">Cerrar caso</h2><p>El cierre es independiente del estado físico y del reconocimiento del aviso.</p></div></header>{event&&<><p><strong>{cameraName(event,cameras)}</strong><br/>{eventTime(event.detectedAt)}</p><p>Se registrará el cierre de este caso. Esta acción no marca a la persona como recuperada o asistida ni reconoce el aviso.</p>{oldCaseAtClosure(event)&&<p className="case-age-warning"><TriangleAlert size={18}/>Este caso tiene al menos 60 días desde su detección. Al cerrarlo queda elegible para eliminarse en la próxima limpieza; no comienza un nuevo plazo de 60 días.</p>}<footer><button type="button" className="secondary-button" disabled={pending} onClick={onClose}>Cancelar</button><button type="button" className="primary-button" disabled={busy||pending||!!event.resolvedAt} onClick={confirm}>{pending?'Cerrando…':'Confirmar cierre'}</button></footer></>}</dialog>;
}
