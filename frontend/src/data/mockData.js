// Replace this demo data with your Python API response when the backend is ready.
export const initialCameras = [
  { id: 1, name: "Cámara 1", location: "Entrada", connected: true, streamUrl: null, sourceUrl: 'rtsp://192.168.1.101:554/stream' },
  { id: 2, name: "Cámara 2", location: "Living", connected: true, streamUrl: null, sourceUrl: 'rtsp://192.168.1.102:554/stream' },
  { id: 3, name: "Cámara 3", location: "Pasillo", connected: true, streamUrl: null, sourceUrl: 'rtsp://192.168.1.103:554/stream' },
  { id: 4, name: "Cámara 4", location: "Patio", connected: false, streamUrl: null, sourceUrl: '' },
];

export const initialHistory = [
  { id:'history-1',date:'2026-08-12',time:'14:32:17',cameraId:2,cameraName:"Cámara 2 – Living",confidence:91.4,notified:true },
  { id:'history-2',date:'2026-08-12',time:'11:08:44',cameraId:1,cameraName:"Cámara 1 – Entrada",confidence:97.2,notified:true },
  { id:'history-3',date:'2026-08-11',time:'22:15:03',cameraId:3,cameraName:"Cámara 3 – Pasillo",confidence:88.9,notified:true },
  { id:'history-4',date:'2026-08-10',time:'09:22:11',cameraId:4,cameraName:"Cámara 4 – Patio",confidence:93.1,notified:true },
  { id:'history-5',date:'2026-08-09',time:'16:03:55',cameraId:3,cameraName:"Cámara 3 – Pasillo",confidence:95.8,notified:false },
  { id:'history-6',date:'2026-08-08',time:'07:44:02',cameraId:1,cameraName:"Cámara 1 – Entrada",confidence:82.7,notified:true },
].map(row => ({...row,status:row.id === 'history-2' ? 'in_progress' : 'recovered',statusSource:'demo',statusUpdatedAt:null}));

export const initialEvents = [
  { id: 'demo-fall', incidentId:'history-2', title: "Caída detectada", detail: "Cámara 1", time: '11:08:44', type: 'alert' },
  { id: 'demo-start', title: "Sistema iniciado", detail: "Todas las cámaras", time: '10:00:00', type: 'info' },
  { id: 'demo-disabled', title: "Cámara 4 deshabilitada", detail: "Cámara 4", time: '09:58:11', type: 'info' },
];
