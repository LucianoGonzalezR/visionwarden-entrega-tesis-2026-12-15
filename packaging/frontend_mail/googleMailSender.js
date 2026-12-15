const providers = new Set(['GMAIL_OAUTH2', 'SMTP', 'DISABLED']);
const senderStates = new Set(['CONNECTED', 'RECONNECT_REQUIRED', 'NOT_CONFIGURED']);
const flowStates = new Set(['IDLE', 'AUTHORIZING', 'WAITING', 'EXCHANGING', 'COMPLETE', 'CANCELLED', 'ERROR']);

const messages = {
  CLOUD_CLIENT_NOT_CONFIGURED: 'La conexión con Google todavía no está configurada en esta instalación. Podés continuar sin correo.',
  CLIENT_NOT_CONFIGURED: 'La conexión con Google todavía no está configurada en esta instalación. Podés continuar sin correo.',
  ACCESS_DENIED: 'No se autorizó la cuenta. Podés intentar de nuevo o continuar sin correo.',
  AUTH_DENIED: 'No se autorizó la cuenta. Podés intentar de nuevo o continuar sin correo.',
  AUTH_CANCELLED: 'Conexión cancelada. Podés volver a intentarlo cuando quieras.',
  AUTHORIZATION_CANCELLED: 'Conexión cancelada. Podés volver a intentarlo cuando quieras.',
  CANCELLED: 'Conexión cancelada. Podés volver a intentarlo cuando quieras.',
  AUTH_TIMEOUT: 'Se terminó el tiempo para conectar la cuenta. Volvé a intentarlo.',
  AUTHORIZATION_TIMEOUT: 'Se terminó el tiempo para conectar la cuenta. Volvé a intentarlo.',
  TIMEOUT: 'Se terminó el tiempo para conectar la cuenta. Volvé a intentarlo.',
  SCOPES_MISSING: 'Google no concedió el permiso necesario para enviar alertas. Volvé a conectar la cuenta y revisá la autorización.',
  INSUFFICIENT_SCOPE: 'Google no concedió el permiso necesario para enviar alertas. Volvé a conectar la cuenta y revisá la autorización.',
  GOOGLE_PERMISSION_MISSING: 'Google no concedió el permiso necesario para enviar alertas. Volvé a conectar la cuenta y revisá la autorización.',
  EMAIL_NOT_VERIFIED: 'No se pudo confirmar la dirección de la cuenta de Google. Probá con otra cuenta.',
  IDENTITY_UNVERIFIED: 'No se pudo confirmar la dirección de la cuenta de Google. Probá con otra cuenta.',
  IDENTITY_NOT_VERIFIED: 'No se pudo confirmar la dirección de la cuenta de Google. Probá con otra cuenta.',
  NETWORK_ERROR: 'No se pudo completar la conexión con Google. Revisá Internet y volvé a intentarlo.',
  TOKEN_EXCHANGE_FAILED: 'No se pudo completar la conexión con Google. Revisá Internet y volvé a intentarlo.',
  USERINFO_FAILED: 'No se pudo confirmar la cuenta de Google. Revisá Internet y volvé a intentarlo.',
  CREDENTIAL_STORE_FAILED: 'Windows no pudo guardar la autorización de la cuenta. Volvé a intentarlo.',
  CREDENTIAL_STORE_UNAVAILABLE: 'Windows no pudo guardar la autorización de la cuenta. Volvé a intentarlo.',
  RECONNECT_REQUIRED: 'La autorización de Google necesita renovarse. Volvé a conectar la cuenta remitente.',
  REFRESH_TOKEN_MISSING: 'Google no dejó una autorización para el envío automático. Volvé a conectar la cuenta.',
  TOKEN_UNAVAILABLE: 'No se pudo recuperar la autorización guardada. Volvé a conectar la cuenta remitente.',
  CLIENT_CONFIG_INVALID: 'La conexión con Google todavía no está configurada en esta instalación. Podés continuar sin correo.',
  OAUTH_DEPENDENCY_MISSING: 'No se pudo preparar la conexión con Google en esta instalación. Podés continuar sin correo.',
  AUTHORIZATION_BUSY: 'Ya hay una conexión con Google en curso. Terminá la autorización en el navegador o cancelala para empezar de nuevo.',
  AUTHORIZATION_FAILED: 'No se pudo completar la conexión con Google. Volvé a intentarlo o continuá sin correo.',
  RESET_PENDING: 'Esperá a que termine el restablecimiento de los datos antes de conectar la cuenta.',
  GOOGLE_TEMPORARILY_UNAVAILABLE: 'Google no está disponible por el momento. Volvé a intentarlo más tarde.',
  GMAIL_API_NOT_ENABLED: 'La conexión de correo necesita completar su configuración en Google. Podés continuar sin correo.',
  GMAIL_RATE_LIMITED: 'Google limitó temporalmente el envío de correo. Volvé a intentarlo más tarde.',
  GMAIL_SEND_UNCONFIRMED: 'No se pudo confirmar el envío del correo. Revisá si llegó antes de volver a enviarlo.',
  GMAIL_SEND_FAILED: 'No se pudo enviar el correo. Revisá la conexión y volvé a intentarlo.',
  ACCOUNT_CHANGED: 'La autorización corresponde a otra cuenta. Volvé a conectar la cuenta remitente.',
};

function safeEmail(value) {
  return typeof value === 'string' && value.length <= 254 && /^[^\s@]+@[^\s@]+$/.test(value) ? value : null;
}

export function publicGoogleMailSender(value) {
  if (!value || !providers.has(value.provider) || !senderStates.has(value.status) ||
      typeof value.configured !== 'boolean' || typeof value.client_configured !== 'boolean') {
    throw new Error('No se pudo confirmar el estado de la cuenta remitente.');
  }
  const flow = value.authorization || {};
  if (flow.in_progress !== undefined && typeof flow.in_progress !== 'boolean') {
    throw new Error('No se pudo confirmar el estado de conexión con Google.');
  }
  const email = safeEmail(value.email);
  if (value.provider === 'GMAIL_OAUTH2' && value.configured && !email) {
    throw new Error('No se pudo confirmar la dirección remitente.');
  }
  return {
    provider: value.provider,
    configured: value.configured,
    email,
    status: value.status,
    clientConfigured: value.client_configured,
    legacySenderAvailable: value.legacy_sender_available === true,
    lastErrorCode: typeof value.last_error_code === 'string' && Object.hasOwn(messages, value.last_error_code) ? value.last_error_code : null,
    authorization: {
      inProgress: flow.in_progress === true,
      status: flowStates.has(flow.status) ? flow.status : (flow.in_progress ? 'AUTHORIZING' : 'IDLE'),
      errorCode: typeof flow.error_code === 'string' && Object.hasOwn(messages, flow.error_code) ? flow.error_code : null,
    },
  };
}

export function googleSenderReady(sender) {
  return Boolean(sender?.provider === 'GMAIL_OAUTH2' && sender.configured &&
    sender.status === 'CONNECTED' && sender.email);
}

export function googleAuthorizationNotice(sender) {
  if (!sender) return '';
  if (sender.authorization.errorCode) return messages[sender.authorization.errorCode];
  if (sender.authorization.inProgress) {
    return sender.authorization.status === 'EXCHANGING'
      ? 'Confirmando la autorización de Google…'
      : 'Terminá la autorización en el navegador que se abrió. Después volvé a esta ventana.';
  }
  if (!sender.clientConfigured) return messages.CLOUD_CLIENT_NOT_CONFIGURED;
  if (sender.lastErrorCode) return messages[sender.lastErrorCode];
  if (sender.status === 'RECONNECT_REQUIRED') return messages.RECONNECT_REQUIRED;
  if (sender.authorization.status === 'CANCELLED') return messages.CANCELLED;
  if (sender.authorization.status === 'ERROR') return 'No se pudo conectar la cuenta. Volvé a intentarlo o continuá sin correo.';
  if (googleSenderReady(sender)) return 'Cuenta vinculada. Revisá la dirección y elegí Continuar con esta cuenta.';
  return 'Conectá la cuenta que enviará las alertas. La dirección destinataria se configura por separado.';
}

export function pollGoogleAuthorization({loadStatus, onStatus, onError, signal,
  intervalMs = 1000, schedule = setTimeout, unschedule = clearTimeout}) {
  const controller = new AbortController();
  let stopped = false, timer = null;
  const stop = () => {
    stopped = true;
    controller.abort();
    if (timer !== null) unschedule(timer);
    timer = null;
    signal?.removeEventListener('abort', stop);
  };
  const again = () => { if (!stopped) timer = schedule(poll, intervalMs); };
  async function poll() {
    timer = null;
    if (stopped) return;
    try {
      const sender = publicGoogleMailSender(await loadStatus(controller.signal));
      if (stopped) return;
      onStatus(sender);
      if (sender.authorization.inProgress) again();
      else stop();
    } catch (error) {
      if (stopped) return;
      onError?.(error);
      again();
    }
  }
  signal?.addEventListener('abort', stop, {once: true});
  if (signal?.aborted) stop();
  else void poll();
  return stop;
}
