import { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { TriangleAlert, Check, CircleHelp, ChevronDown, HeartHandshake } from 'lucide-react';
import {eventStates} from '../data/eventStates.js';

const icons={FALL_DETECTED:TriangleAlert,RECOVERED:Check,ASSISTED:HeartHandshake,UNKNOWN:CircleHelp};
const choices=Object.entries(eventStates).map(([value,title])=>({value,title,icon:icons[value]}));
export default function PhysicalStatusPicker({event,onChange,disabled,available,showSource=true}) {
  const [position,setPosition]=useState(null);
  const trigger=useRef(),menu=useRef(),menuId=useId();
  const selected=choices.find(choice=>choice.value===event.status)||choices[2],Icon=selected.icon;
  const close=restore=>{setPosition(null);if(restore)trigger.current?.focus();};
  useEffect(()=>{
    if(!position)return;
    menu.current?.querySelector('[aria-checked="true"]')?.focus();
    const outside=e=>{if(!trigger.current?.contains(e.target)&&!menu.current?.contains(e.target))close(false);};
    const dismiss=()=>close(false);
    document.addEventListener('pointerdown',outside);document.addEventListener('scroll',dismiss,true);window.addEventListener('resize',dismiss);
    return()=>{document.removeEventListener('pointerdown',outside);document.removeEventListener('scroll',dismiss,true);window.removeEventListener('resize',dismiss);};
  },[position]);
  useEffect(()=>{if(disabled||!available)setPosition(null);},[disabled,available]);
  function open(){if(disabled||!available)return;const rect=trigger.current.getBoundingClientRect();setPosition({left:Math.max(8,Math.min(rect.left,window.innerWidth-212)),top:rect.bottom+210<window.innerHeight?rect.bottom+6:Math.max(8,rect.top-204)});}
  function keyboard(e){const options=[...menu.current.querySelectorAll('[role="menuitemradio"]')],index=options.indexOf(document.activeElement);if(e.key==='Escape'){e.preventDefault();close(true);}else if(e.key==='Tab')close(false);else if(['ArrowDown','ArrowUp','Home','End'].includes(e.key)){e.preventDefault();const next=e.key==='Home'?0:e.key==='End'?options.length-1:(index+(e.key==='ArrowDown'?1:-1)+options.length)%options.length;options[next].focus();}}
  return <div className="physical-status"><button ref={trigger} type="button" className={`physical-badge physical-state-trigger ${event.status.toLowerCase()}`} disabled={disabled||!available} title={available?"Cambiar estado físico":"Los cambios manuales requieren actualizar el servicio local"} aria-label={`Evento ${event.id}: ${selected.title}. Change physical state`} aria-haspopup="menu" aria-expanded={!!position} aria-controls={position?menuId:undefined} onClick={()=>position?close(false):open()} onKeyDown={e=>{if(['ArrowDown','ArrowUp'].includes(e.key)){e.preventDefault();open();}}}><Icon size={14}/>{selected.title}<ChevronDown size={13}/></button>{showSource&&<small className="physical-state-source">{event.statusSource==='MANUAL'?'Manual':event.statusSource==='AUTO'?"Automático":"Origen no disponible"}</small>}{position&&createPortal(<div ref={menu} id={menuId} role="menu" aria-label="Cambiar estado físico" className="incident-status-menu physical-state-menu" style={position} onKeyDown={keyboard}><span className="status-menu-caption">Estado físico</span>{choices.map(choice=><button key={choice.value} role="menuitemradio" aria-checked={event.status===choice.value} className={`status-option ${choice.value.toLowerCase()}`} onClick={()=>{close(true);if(event.status!==choice.value)onChange(event.id,choice.value);}}><choice.icon size={16}/><span>{choice.title}</span>{event.status===choice.value&&<Check size={14}/>}</button>)}</div>,document.body)}</div>;
}
