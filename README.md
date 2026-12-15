# VisionWarden

Entrega final académica · versión 0.9.1 · interfaz en español de Argentina.

VisionWarden monitorea cámaras IP y detecta posibles caídas mediante MediaPipe y
Random Forest v3. React presenta video, alertas e historial; FastAPI coordina
capturas y detectores independientes por cámara. SQLite guarda configuración y eventos.
Las credenciales se protegen mediante Windows y el correo remitente usa Gmail OAuth2.

## Estructura

- `backend/`: API local, cámaras, detección, persistencia, seguridad y notificaciones.
- `frontend/`: interfaz React, estilos, recursos y pruebas del cliente.
- `motor_visionwarden.py`: motor multipersona utilizado por el backend.
- `investigacion/`: captura, anotación, procesamiento, entrenamiento y evaluación de la v3.
- `tests/`: pruebas automatizadas del producto y de la cadena de investigación.
- `packaging/`: construcción del ejecutable y del instalador Windows.
- `docs/`: contratos de datos, seguridad, correo y verificación final.
- `desktop.py`: ventana nativa y ciclo de vida de la aplicación.
- `abrir_visionwarden.py`: ejecución de la interfaz compilada desde fuentes.

Se retiraron los motores experimentales, las versiones anteriores de entrenamiento,
las pruebas manuales sueltas y las plantillas transitorias. Las pruebas automatizadas
se conservan porque verifican el producto; no se incluyen en el instalador.
Los respaldos de desarrollo permanecen fuera de este repositorio.

## Recursos y datos

Extraer `Modelo_final_VisionWarden_v3.zip` en esta raíz: restaura
`models/random_forest_v3.joblib` y `models/pose_landmarker_full.task`.
No se necesita el modelo v2 para usar la aplicación ni para evaluar la v3.
Para reproducir la evaluación, extraer también los ZIP de `Modelos/Datasets/`.
Los videos de investigación son privados y se entregan por separado.

No se incluyen .env personales, contraseñas, tokens OAuth, bases operativas,
historial de instalaciones, dependencias descargadas ni archivos temporales.
Las instalaciones existentes conservan sus datos y credenciales; el módulo
`backend/compatibilidad_datos.py` reconoce los nombres internos de versiones anteriores.
Las nuevas instalaciones usan los nombres VisionWarden.

## Ejecutar desde fuentes

Windows x64, Python 3.12 y Node.js. En PowerShell, desde esta raíz:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements_backend_dev.txt
cd frontend
npm ci
npm run build
cd ..
python abrir_visionwarden.py --check-only
python abrir_visionwarden.py
```

El lanzador usa el perfil de la aplicación instalada: no iniciar simultáneamente
la ventana instalada y el lanzador. Para el producto terminado se recomienda el
instalador `VisionWarden-Setup-0.9.1-x64.exe`, sin Python ni Node en el equipo destino.
Cada instalación configura sus cámaras, el correo remitente y el destinatario.
El cliente público de Google incluido identifica a la aplicación y no autoriza
ninguna cuenta por sí mismo. La revisión de Google sigue siendo un trámite externo.

## Pruebas

```powershell
python -m pytest tests -q
cd frontend
npm test
```

Los escenarios automáticos usan datos temporales y sustitutos de cámaras/Google.
La evidencia y el alcance de las verificaciones están en `docs/VERIFICACION-FINAL.md`.

## Evaluar el modelo final

Con los recursos y datasets extraídos, ejecutar la línea completa:

```powershell
python -m investigacion.evaluar_modelo_visionwarden_v3 --upfall-csv dataset_visionwarden_ml/prep_20261004_110905/ventanas.csv --real-csv dataset_real_visionwarden_v3/prepared/run_20261206_001/ventanas_real_v3.csv --candidate-model models/random_forest_v3.joblib --take-inventory dataset_real_visionwarden_v3/prepared/run_20261206_001/resumen_tomas_v3.csv --output evaluaciones_visionwarden/evaluacion_final
```

No se entrena ni se selecciona un umbral con TEST. El CSV real_v3 ya contiene
el conjunto propio original y la ampliación: no concatenar el original otra vez.
El evaluador conserva las comprobaciones de origen y separación de los datos.
Las métricas offline no equivalen a una evaluación clínica ni reproducen toda la
máquina de estados del motor en vivo. `--baseline-model` queda como comparación
opcional para investigaciones posteriores, sin distribuir modelos anteriores.

Los comandos de captura, anotación, procesamiento y entrenamiento se consultan con
`python -m investigacion.<modulo> --help`. Las funciones compartidas permanecen
separadas de los comandos para mantener sus imports reproducibles.

UP-Fall oficial: https://sites.google.com/up.edu.mx/har-up/
Martínez-Villaseñor et al. (2019), Sensors 19(9), 1988, DOI 10.3390/s19091988.
La entrega de datasets documenta el subconjunto exacto y conserva los archivos
de investigación originales por hash, incluidos sus metadatos históricos.

## Construir para Windows

Instalar `requirements_desktop.txt`, disponer de Inno Setup y del bootstrapper
oficial WebView2 según `packaging/VisionWarden.iss`, y ejecutar:

```powershell
.\packaging\build_windows.ps1 -FrontendPath .\frontend -PythonPath .\.venv\Scripts\python.exe
```

El constructor usa una lista explícita de recursos, incorpora solamente la v3
y audita que el producto no incluya datasets, bases, credenciales ni pruebas.
Conserva el AppId de Windows para actualizar instalaciones existentes.
