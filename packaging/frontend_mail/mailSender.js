export function publicMailSender(value) {
  if (!value || !['LEGACY','SMTP','DISABLED'].includes(value.mode) || typeof value.host!=='string' || !Number.isInteger(value.port) || typeof value.username!=='string' || typeof value.sender_email!=='string' || typeof value.password_configured!=='boolean' || typeof value.configured!=='boolean') throw new Error('No se pudo confirmar la configuración del remitente.');
  return {mode:value.mode,host:value.host,port:value.port,username:value.username,senderEmail:value.sender_email,passwordConfigured:value.password_configured,configured:value.configured};
}
export function senderChanges(value,password) {
  const body={host:value.host.trim(),port:Number(value.port),username:value.username.trim(),sender_email:value.senderEmail.trim()};
  if(password) body.password=password;
  return body;
}
