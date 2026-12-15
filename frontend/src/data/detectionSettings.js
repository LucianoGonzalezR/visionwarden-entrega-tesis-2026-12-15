export function validNotificationEmail(value) {
  const email=value.trim();
  if(!email)return true;
  if(email.length>254||/\s/.test(email))return false;
  const parts=email.split('@');
  if(parts.length!==2)return false;
  const [local,domain]=parts;
  if(!local||local.length>64||!/^[a-zA-Z0-9.!#$%&'*+/=?^_`{|}~-]+$/.test(local)||local.startsWith('.')||local.endsWith('.')||local.includes('..'))return false;
  const labels=domain.split('.');
  return labels.length>=2&&labels.every(label=>/^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$/.test(label))&&labels.at(-1).length>=2;
}
