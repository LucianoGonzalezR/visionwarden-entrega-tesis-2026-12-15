import { useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Clock3, PersonStanding, HeartHandshake, ChevronDown, Check } from 'lucide-react';

export const fallStatuses = { in_progress: "En curso", recovered: "Recuperada", assisted: "Asistida" };
const statusIcons = { in_progress: Clock3, recovered: PersonStanding, assisted: HeartHandshake };
const choices = Object.keys(fallStatuses);

export default function FallStatus({ incident, onChange }) {
  const [position, setPosition] = useState(null);
  const trigger = useRef();
  const menu = useRef();
  const menuId = useId();
  const Icon = statusIcons[incident.status];
  const close = (restoreFocus = false) => { setPosition(null); if (restoreFocus) trigger.current?.focus(); };

  useEffect(() => {
    if (!position) return;
    menu.current?.querySelector('[aria-checked="true"]')?.focus();
    const outside = event => { if (!trigger.current?.contains(event.target) && !menu.current?.contains(event.target)) close(); };
    const dismiss = () => close();
    document.addEventListener('pointerdown', outside);
    window.addEventListener('resize', dismiss);
    document.addEventListener('scroll', dismiss, true);
    return () => { document.removeEventListener('pointerdown', outside); window.removeEventListener('resize', dismiss); document.removeEventListener('scroll', dismiss, true); };
  }, [position]);

  function open() {
    const bounds = trigger.current.getBoundingClientRect();
    const height = 148;
    setPosition({ left: Math.max(8, Math.min(bounds.left, window.innerWidth - 204)), top: bounds.bottom + height + 8 <= window.innerHeight ? bounds.bottom + 6 : Math.max(8, bounds.top - height - 6) });
  }
  function keyboard(event) {
    const options = [...menu.current.querySelectorAll('[role="menuitemradio"]')];
    const index = options.indexOf(document.activeElement);
    if (event.key === 'Escape') { event.preventDefault(); close(true); }
    else if (event.key === 'Tab') close();
    else if (['ArrowDown','ArrowUp','Home','End'].includes(event.key)) {
      event.preventDefault();
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? options.length - 1 : (index + (event.key === 'ArrowDown' ? 1 : -1) + options.length) % options.length;
      options[next].focus();
    }
  }

  return <div className="fall-status"><button ref={trigger} className={`incident-status-button ${incident.status}`} aria-label={`Estado de la caída ${incident.id}: ${fallStatuses[incident.status]}`} aria-haspopup="menu" aria-expanded={Boolean(position)} aria-controls={position ? menuId : undefined} onClick={() => position ? close() : open()} onKeyDown={event => {if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {event.preventDefault();open();}}}><Icon size={14} /><span>{fallStatuses[incident.status]}</span><ChevronDown className="status-chevron" size={13} /></button><span className="status-source">{incident.statusSource === 'manual' ? 'Manual' : incident.statusSource === 'ai' ? 'AI' : "Demostración"}</span>
    {position && createPortal(<div ref={menu} id={menuId} role="menu" aria-label="Cambiar estado de la caída" className="incident-status-menu" style={position} onKeyDown={keyboard}><span className="status-menu-caption">Estado de la caída</span>{choices.map(value => {const OptionIcon = statusIcons[value];return <button key={value} role="menuitemradio" aria-checked={incident.status === value} className={`status-option ${value}`} onClick={() => {onChange(incident.id,value);close(true);}}><OptionIcon size={16} /><span>{fallStatuses[value]}</span>{incident.status === value && <Check size={14} />}</button>;})}</div>,document.body)}
  </div>;
}
