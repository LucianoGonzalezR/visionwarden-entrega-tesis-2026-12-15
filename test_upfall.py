"""FallGuard: inspeccion de poses UP-Fall (no clasifica caidas).
Ejecutar junto a main.py: python test_upfall.py
Tambien: python test_upfall.py --images "L:/ruta/camera1" --no-display
Usa models/pose_landmarker_full.task relativo a este archivo.
Los CSV se guardan en resultados_upfall/ en una carpeta nueva por ejecucion.
"""
import argparse
import csv
from datetime import datetime
import json
import math
from pathlib import Path
import re
import time

BASE = Path(__file__).resolve().parent
CONNECTIONS = [(0,1),(1,2),(2,3),(0,4),(4,5),(5,6),(9,10),
               (11,12),(11,13),(13,15),(12,14),(14,16),(11,23),
               (12,24),(23,24),(23,25),(25,27),(24,26),(26,28),
               (27,29),(29,31),(28,30),(30,32)]


def image_time(path):
    # Ejemplo UP-Fall: 2018-07-04T12_04_17.738369.png
    match = re.fullmatch(r'(\d{4}-\d{2}-\d{2})T(\d{2})[_:](\d{2})[_:](\d{2})(\.\d{1,6})?', path.stem)
    if not match:
        raise ValueError(f'Nombre sin timestamp reconocido: {path.name}')
    date, hour, minute, second, fraction = match.groups()
    return datetime.fromisoformat(f'{date}T{hour}:{minute}:{second}{fraction or ""}')


def collect_images(folder):
    # Una carpeta de una sola camara e intento. No mezcla subcarpetas.
    files = [p for p in folder.iterdir() if p.suffix.lower() in {'.png','.jpg','.jpeg'}]
    if not files:
        raise ValueError('La carpeta no contiene imagenes. Selecciona la carpeta que contiene los PNG directamente.')
    frames = sorted(((image_time(p), p) for p in files), key=lambda item: item[0])
    origin = frames[0][0]
    result = []
    previous = -1
    for stamp, path in frames:
        ms = round((stamp-origin).total_seconds()*1000)
        if ms <= previous:
            raise ValueError('Timestamps duplicados o separados por menos de 1 ms. Revisa que no mezclaste camaras.')
        result.append((stamp, path, ms))
        previous = ms
    return result


def torso_angle(landmarks, width, height):
    sx = (landmarks[11].x + landmarks[12].x)/2
    sy = (landmarks[11].y + landmarks[12].y)/2
    hx = (landmarks[23].x + landmarks[24].x)/2
    hy = (landmarks[23].y + landmarks[24].y)/2
    dx, dy = (sx-hx)*width, (sy-hy)*height
    return math.degrees(math.atan2(abs(dy), abs(dx))) if math.hypot(dx,dy)>1e-6 else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--images', type=Path, help='Carpeta de una sola camara/intento')
    parser.add_argument('--model', type=Path, default=BASE/'models'/'pose_landmarker_full.task')
    parser.add_argument('--max-poses', type=int, default=10)
    parser.add_argument('--no-display', action='store_true')
    args = parser.parse_args()
    if args.max_poses < 1:
        raise ValueError('--max-poses debe ser mayor que cero.')
    if args.images is None:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        selected = filedialog.askdirectory(title='Selecciona los PNG de UNA camara de UP-Fall')
        root.destroy()
        if not selected:
            print('Seleccion cancelada.')
            return
        args.images = Path(selected)
    if not args.images.is_dir():
        raise ValueError(f'No existe la carpeta: {args.images}')
    if not args.model.is_file():
        raise ValueError(f'No se encontro el modelo: {args.model}\nColoca este script junto a main.py y la carpeta models.')
    frames = collect_images(args.images)
    import cv2
    import mediapipe as mp
    import numpy as np
    output = BASE/'resultados_upfall'/datetime.now().strftime('%Y%m%d_%H%M%S_%f')
    output.mkdir(parents=True, exist_ok=False)
    options = mp.tasks.vision.PoseLandmarkerOptions(
        base_options=mp.tasks.BaseOptions(model_asset_path=str(args.model)),
        running_mode=mp.tasks.vision.RunningMode.VIDEO,
        num_poses=args.max_poses, min_pose_detection_confidence=0.5,
        min_pose_presence_confidence=0.5, min_tracking_confidence=0.5)
    window = 'FallGuard - UP-Fall | ESPACIO pausa | N paso | Q salir'
    processed = detected = unreadable = 0
    stopped = False
    paused = True
    inference_times = []
    print(f'Imagenes: {len(frames)} | Duracion: {frames[-1][2]/1000:.3f} s')
    print('Esto evalua extraccion de poses, NO deteccion de caidas.')
    print('Pose index es el indice del frame, NO una identidad persistente.')
    print(f'Resultados: {output}')
    if not args.no_display:
        cv2.namedWindow(window, cv2.WINDOW_NORMAL)
        cv2.resizeWindow(window, 960, 540)
    try:
        with mp.tasks.vision.PoseLandmarker.create_from_options(options) as detector, \
                (output/'frames.csv').open('w',newline='',encoding='utf-8') as ff, \
                (output/'keypoints.csv').open('w',newline='',encoding='utf-8') as kf:
            fw, kw = csv.writer(ff), csv.writer(kf)
            fw.writerow(['frame_index','filename','timestamp','elapsed_ms','status','poses','inference_ms'])
            kw.writerow(['frame_index','filename','elapsed_ms','pose_index_not_track_id','landmark_index',
                         'x','y','z','visibility','presence','torso_angle_deg','torso_min_visibility'])
            for index, (stamp, path, ms) in enumerate(frames):
                begin = time.perf_counter()
                # imdecode soporta rutas de Windows con caracteres no ASCII.
                frame = cv2.imdecode(np.fromfile(str(path),dtype=np.uint8),cv2.IMREAD_COLOR)
                if frame is None:
                    unreadable += 1
                    fw.writerow([index,path.name,stamp.isoformat(),ms,'unreadable', '', ''])
                    continue
                rgb = cv2.cvtColor(frame,cv2.COLOR_BGR2RGB)
                start = time.perf_counter()
                result = detector.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB,data=rgb),ms)
                duration = (time.perf_counter()-start)*1000
                inference_times.append(duration)
                poses = result.pose_landmarks
                processed += 1
                detected += bool(poses)
                fw.writerow([index,path.name,stamp.isoformat(),ms,'ok',len(poses),round(duration,3)])
                height,width = frame.shape[:2]
                for pose_index, landmarks in enumerate(poses):
                    angle = torso_angle(landmarks,width,height)
                    torso_vis = min(landmarks[i].visibility for i in (11,12,23,24))
                    for j,lm in enumerate(landmarks):
                        kw.writerow([index,path.name,ms,pose_index,j,lm.x,lm.y,lm.z,lm.visibility,
                                     lm.presence,angle,torso_vis])
                    if args.no_display:
                        continue
                    def point(j):
                        return (int(landmarks[j].x*width),int(landmarks[j].y*height))
                    for a,b in CONNECTIONS:
                        if min(landmarks[a].visibility,landmarks[b].visibility)>=0.5:
                            cv2.line(frame,point(a),point(b),(0,255,0),2)
                    for j,lm in enumerate(landmarks):
                        if lm.visibility>=0.5:
                            cv2.circle(frame,point(j),3,(0,0,255),-1)
                    text = f'Pose {pose_index+1}: {angle:.1f} deg' if angle is not None and torso_vis>=0.5 else f'Pose {pose_index+1}: torso incierto'
                    cv2.putText(frame,text,(15,90+pose_index*24),cv2.FONT_HERSHEY_SIMPLEX,0.6,(255,255,0),2)
                if args.no_display:
                    continue
                cv2.putText(frame,f'Frame {index+1}/{len(frames)} | {ms/1000:.2f}s | Poses: {len(poses)}',
                            (15,30),cv2.FONT_HERSHEY_SIMPLEX,0.6,(255,255,255),2)
                cv2.putText(frame,'ESPACIO: pausa | N: siguiente | Q: salir',(15,58),
                            cv2.FONT_HERSHEY_SIMPLEX,0.6,(255,255,255),2)
                cv2.imshow(window,frame)
                # Mantiene tiempos originales cuando la CPU alcanza; nunca salta frames.
                interval = frames[index+1][2]-ms if index+1<len(frames) else 50
                wait = max(1,round(interval-(time.perf_counter()-begin)*1000))
                key = cv2.waitKey(wait)&0xff
                if key==32:
                    paused = not paused
                elif key==ord('n'):
                    paused = True
                elif key in (ord('q'),27):
                    stopped = True
                while paused and not stopped:
                    key = cv2.waitKey(30)&0xff
                    if key==32:
                        paused = False
                    elif key==ord('n'):
                        break
                    elif key in (ord('q'),27) or cv2.getWindowProperty(window,cv2.WND_PROP_VISIBLE)<1:
                        stopped = True
                if stopped or cv2.getWindowProperty(window,cv2.WND_PROP_VISIBLE)<1:
                    stopped = True
                    break
    finally:
        if not args.no_display:
            cv2.destroyAllWindows()
    summary = {'images_found':len(frames),'processed_frames':processed,'unreadable_frames':unreadable,
               'frames_with_pose':detected,'frames_without_pose':processed-detected,
               'pose_coverage_percent':round(100*detected/processed,2) if processed else None,
               'mean_inference_ms':round(sum(inference_times)/len(inference_times),2) if inference_times else None,
               'stopped_early':stopped,'source_folder':str(args.images.resolve()),
               'model':str(args.model.resolve()),'mediapipe_version':mp.__version__,
               'max_poses':args.max_poses,'note':'Cobertura de poses NO es accuracy de deteccion de caidas. Sin etiquetas de caida.'}
    (output/'resumen.json').write_text(json.dumps(summary,indent=2,ensure_ascii=False),encoding='utf-8')
    print(json.dumps(summary,indent=2,ensure_ascii=False))
    print(f'Finalizado. Resultados en: {output}')


if __name__=='__main__':
    try:
        main()
    except (ValueError,FileNotFoundError,ImportError) as exc:
        raise SystemExit(f'Error: {exc}')
