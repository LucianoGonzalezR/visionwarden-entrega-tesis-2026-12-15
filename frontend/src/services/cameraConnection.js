import {request,ApiError} from './api.js';

// Proposed contracts: never enable a write/test from a mere endpoint name.
export function cameraCapabilities(spec) {
  const resolve=s=>s?.$ref?.startsWith('#/components/schemas/')?resolve(spec.components?.schemas?.[s.$ref.split('/').pop()]):s;
  const properties=s=>{
    const value=resolve(s);
    if (!value) return {};
    return {...Object.assign({},...(value.allOf||[]).map(properties)),...value.properties};
  };
  const connectionSchema=operation=>{
    const c=properties(operation?.requestBody?.content?.['application/json']?.schema).connection;
    const resolved=resolve(c);
    const candidates=[resolved,...(resolved?.anyOf||resolved?.oneOf||[]).map(resolve)];
    return candidates.some(s=>{
      const p=properties(s);
      return ['type','mode','host','port','path','url','username','password'].every(key=>key in p);
    });
  };
  const testResponse=operation=>Object.entries(operation?.responses||{}).some(([code,response])=>/^2\d\d$/.test(code)&&resolve(properties(response.content?.['application/json']?.schema).connected)?.type==='boolean');
  const detailPath=Object.keys(spec.paths||{}).find(path=>/^\/api\/cameras\/\{[^}]+\}$/.test(path));
  const savedTestPath=Object.keys(spec.paths||{}).find(path=>/^\/api\/cameras\/\{[^}]+\}\/test$/.test(path));
  const draftTest=spec.paths?.['/api/cameras/test-connection']?.post;
  return {
    create:connectionSchema(spec.paths?.['/api/cameras']?.post),
    update:connectionSchema(spec.paths?.[detailPath]?.patch),
    savedTest:Boolean(testResponse(spec.paths?.[savedTestPath]?.post)),
    draftTest:Boolean(connectionSchema(draftTest)&&testResponse(draftTest)),
  };
}
export async function getCameraCapabilities(signal) {
  try { return cameraCapabilities(await request('/openapi.json',{signal})); }
  catch(error) { if(signal?.aborted)throw error;return {create:false,update:false,savedTest:false,draftTest:false}; }
}
export async function testCameraConnection({id,connection},signal) {
  const result=await request(connection?'/api/cameras/test-connection':`/api/cameras/${id}/test`,{method:'POST',...(connection?{body:{connection,...(id?{camera_id:id}:{})}}:{}),signal});
  if(typeof result?.connected!=='boolean') throw new ApiError("El servicio local no devolvió un resultado válido para la prueba de conexión.");
  // Never display raw backend messages: they may include source URLs or credentials.
  return {connected:result.connected};
}
