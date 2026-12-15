export const eventStates={FALL_DETECTED:"Caída detectada",RECOVERED:"Recuperada",ASSISTED:"Asistida",UNKNOWN:"Desconocido"};
export const eventStateValues=Object.keys(eventStates);
// Temporary read compatibility. All UI and write contracts use the final names.
export const normalizeEventState=value=>value==='ON_GROUND'?'FALL_DETECTED':value;
export const activeEvent=event=>['FALL_DETECTED','UNKNOWN'].includes(event.status);
export const completedEvent=event=>['RECOVERED','ASSISTED'].includes(event.status);
