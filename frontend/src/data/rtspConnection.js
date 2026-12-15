export const QUICK_PATH = '/Streaming/Channels/101';
export const emptyConnection = () => ({mode:'quick',host:'',port:'554',url:'',username:'',password:''});

export function parseRtspUrl(value) {
  const text = value.trim();
  if (!/^rtsps?:\/\//i.test(text) || /\s/.test(text)) throw new Error("Ingresá una URL RTSP válida, sin espacios.");
  let url;
  try { url = new URL(text); } catch { throw new Error("Ingresá una URL RTSP válida, con la dirección de la cámara."); }
  if (!url.hostname || url.hash) throw new Error("Ingresá una dirección y quitá el fragmento de la URL (#).");
  if (url.username || url.password || text.slice(text.indexOf('://')+3).split(/[/?#]/)[0].includes('@')) throw new Error("No incluyas credenciales en la URL. Usá los campos Usuario y Contraseña.");
  if (url.port && (!/^\d+$/.test(url.port) || +url.port < 1 || +url.port > 65535)) throw new Error("El puerto RTSP debe estar entre 1 y 65535.");
  if (url.pathname && !url.pathname.startsWith('/')) throw new Error("La ruta del video debe empezar con /.");
  return url;
}

export function quickUrl(host, port) {
  const text = host.trim();
  if (!text || /[\s/@?#\\]/.test(text) || text.includes('://')) throw new Error("Ingresá una dirección IP o un nombre de servidor, sin URL ni ruta.");
  const authority = text.includes(':') && !text.startsWith('[') ? `[${text}]` : text;
  if (!/^\d+$/.test(String(port)) || +port < 1 || +port > 65535) throw new Error("El puerto RTSP debe estar entre 1 y 65535.");
  const url = parseRtspUrl(`rtsp://${authority}:${Number(port)}${QUICK_PATH}`);
  // URL accepts arbitrary hosts for non-special schemes; reject malformed IPv4 and host labels explicitly.
  if (!url.hostname.startsWith('[')) {
    const hostname = url.hostname;
    if (/^[\d.]+$/.test(hostname) && hostname.includes('.')) {
      if (hostname.split('.').length !== 4 || hostname.split('.').some(part=>!/^\d{1,3}$/.test(part)||+part>255)) throw new Error("Ingresá una dirección IP válida.");
    } else if (hostname.length>253 || hostname.replace(/\.$/,'').split('.').some(label=>! /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/i.test(label))) throw new Error("Ingresá un nombre de servidor válido.");
  }
  return url;
}

export function buildConnection(draft, passwordConfigured=false) {
  const url = draft.mode==='quick' ? quickUrl(draft.host,draft.port) : parseRtspUrl(draft.url);
  const username = draft.username.trim();
  if (/[\r\n\0]/.test(username) || /[\r\n\0]/.test(draft.password)) throw new Error("El usuario y la contraseña no pueden contener caracteres de control.");
  if (username && !draft.password && !passwordConfigured) throw new Error("Ingresá una contraseña para este usuario.");
  return {type:'rtsp',mode:draft.mode,...(draft.mode==='quick'?{host:url.hostname,port:Number(draft.port),path:QUICK_PATH}:{url:url.href}),username,...(draft.password?{password:draft.password}:{})};
}

export function connectionPreview(draft) {
  try {
    const url = draft.mode==='quick' ? quickUrl(draft.host,draft.port) : parseRtspUrl(draft.url);
    const marker = draft.username.trim() ? `${encodeURIComponent(draft.username.trim())}:••••@` : '';
    return `${url.protocol}//${marker}${url.host}${url.pathname}${url.search}`;
  } catch { return ''; }
}

export function switchConnectionMode(draft, mode) {
  if (mode===draft.mode) return draft;
  if (mode==='advanced') return {...draft,mode,url:draft.host.trim()?quickUrl(draft.host,draft.port).href:draft.url};
  if (!draft.url.trim()) return {...draft,mode};
  const url=parseRtspUrl(draft.url);
  if (url.protocol!=='rtsp:' || url.pathname!==QUICK_PATH || url.search) throw new Error("Mantené el modo Avanzada para esta ruta, protocolo o parámetros personalizados. Cambiar de modo modificaría la conexión.");
  return {...draft,mode,host:url.hostname,port:url.port||'554'};
}

// Only public connection fields may enter editor state. Discard passwords and old source_url entirely.
export function publicCameraDetail(row) {
  const result={id:row.id,name:row.name,location:row.location,position:row.position,enabled:row.enabled,connection:null};
  const c=row.connection;
  if (!c || c.type!=='rtsp') return result;
  try {
    const host=typeof c.host==='string'&&c.host.includes(':')&&!c.host.startsWith('[')?`[${c.host}]`:c.host;
    const url=c.mode==='advanced'&&typeof c.url==='string'?parseRtspUrl(c.url):parseRtspUrl(`rtsp://${host}:${c.port}${c.path||'/'}`);
    result.connection={type:'rtsp',mode:c.mode==='advanced'?'advanced':'quick',host:url.hostname,port:Number(url.port||554),path:url.pathname+url.search,url:url.href,username:typeof c.username==='string'?c.username:'',password_configured:c.password_configured===true};
  } catch { /* Unsafe or incomplete legacy connection stays opaque. */ }
  return result;
}

export function draftFromConnection(connection) {
  if (!connection) return emptyConnection();
  const mode=connection.mode==='advanced'||connection.path!==QUICK_PATH?'advanced':'quick';
  return {...emptyConnection(),mode,host:connection.host,port:String(connection.port),url:connection.url,username:connection.username};
}

export function cameraPayload(metadata,draft,changeConnection,passwordConfigured=false) {
  if (!metadata.name.trim()) throw new Error("Ingresá un nombre para la cámara.");
  if (!Number.isInteger(metadata.position)||metadata.position<1||metadata.position>4) throw new Error("Elegí una posición en la grilla entre 1 y 4.");
  return {name:metadata.name.trim(),location:metadata.location.trim(),position:metadata.position,enabled:!!metadata.enabled,...(changeConnection?{connection:buildConnection(draft,passwordConfigured)}:{})};
}

export function confirmsConnection(detail,sent) {
  const c=detail?.connection;
  if(!c || c.username!==sent.username || (sent.password && !c.password_configured))return false;
  const expected=sent.mode==='quick'?quickUrl(sent.host,sent.port):parseRtspUrl(sent.url);
  const actual=parseRtspUrl(c.url);
  return actual.href===expected.href;
}
