# VisionWarden — entrega académica 0.9.0

Fecha de congelación: 15/12/2026. Aplicación Windows con React, FastAPI, SQLite,
MediaPipe y Random Forest v3. El nombre histórico
`main_fallguard_v2_multipersona_visual.py` corresponde al motor actual que carga v3.

## Contenido

- `backend/`: API, captura multicámara, sesiones locales, persistencia, retención y correo.
- `frontend/`: React/Vite, recursos públicos y pruebas.
- Scripts `.py` de raíz: ejecución y cadena de investigación (captura, anotación,
  preparación, entrenamiento y evaluación). Se conserva su ubicación para no romper imports.
- `tests/`: pruebas automatizadas. Ejecutar `pytest tests`, no toda la raíz.
- `packaging/`: constructor propio PyInstaller + Inno Setup, sin herramientas descargadas.
- `backend/*.md`: contratos y evidencia técnica de la entrega.

El prototipo obsoleto `main.py`, con configuración personal embebida, se excluyó.
Los originales de trabajo permanecen intactos; las rutas absolutas heredadas se
hicieron relativas solamente en esta copia de entrega. El inventario externo
registra hashes de origen/exportación. No contiene bases operativas, .env,
contraseñas, tokens, logs reales, videos personales ni dependencias descargadas.

## Preparar el entorno

Entorno validado: Windows x64 y Python 3.12; versiones científicas en los archivos
requirements y entorno-validado.json. Desde esta raíz, en PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements_backend_dev.txt
cd frontend
npm ci
npm run build
cd ..
```

Extraer `03_Modelos_resultados_y_UPFall_procesado.zip` en esta misma raíz. Restaurará
`models/pose_landmarker_full.task`, los bundles originales RF v1/v2/v3, resultados
y los CSV de UP-Fall realmente utilizados. Los modelos se separan del repositorio
para conservar las evidencias originales y sus manifiestos en la entrega restringida.
Extraer los ZIP de datasets propios en esta raíz si se quiere reevaluar o entrenar.

## Ejecutar y configurar

```powershell
python abrir_visionwarden.py --frontend-dir frontend/dist --check-only
python abrir_visionwarden.py --frontend-dir frontend/dist
```

Este lanzador usa el perfil Windows de la aplicación instalada. En un usuario
nuevo aparece la configuración inicial; en esta PC conserva los datos existentes.
Configurar cámaras propias desde la app y autorizar voluntariamente el remitente
Google; el destinatario se configura por separado. La identidad pública del cliente
OAuth incluida no contiene tokens de usuario ni cuentas autorizadas. La revisión
de marca/permisos Google seguía pendiente al preparar esta entrega.

Para abrir la ventana nativa desde fuentes: instalar requirements_desktop.txt,
copiar/compilar los recursos mediante el constructor de packaging y usar desktop.py.
El instalador 0.9.0 entregado separadamente permite evaluar el producto sin Python/Node.

## Pruebas

```powershell
python -m pytest tests -q
cd frontend
npm test
cd ..
```

Las pruebas usan datos temporales y sustitutos de cámara/Google; no acreditan por sí
solas entrega real de correo. El reporte histórico distingue 304 aprobadas + una
omitida, 81 específicas posteriores y 105 de React; no se suman como pruebas únicas.

## Reproducir la comparación v2/v3

Con los tres ZIP de datos/recursos extraídos, ejecutar esta línea completa:

```powershell
python evaluar_modelo_fallguard_v3.py --upfall-csv dataset_fallguard_ml/prep_20261004_110905/ventanas.csv --real-csv dataset_real_fallguard_v3/prepared/run_20261206_001/ventanas_real_v3.csv --baseline-model modelos_fallguard/rf_v2_20261006_115336/modelo_random_forest_v2.joblib --candidate-model modelos_fallguard/rf_v3_20261206_001/modelo_random_forest_v3.joblib --take-inventory dataset_real_fallguard_v3/prepared/run_20261206_001/resumen_tomas_v3.csv --output evaluaciones_fallguard/reproduccion_entrega
```

El CSV real_v3 YA contiene los datos del conjunto propio original más las tomas
nuevas: no concatenarlo otra vez con el CSV original. Se conservan los hashes de
los CSV y modelos originales. Sus campos de procedencia pueden contener rutas de
la PC de captura; no son credenciales. No mover TRAIN/VALIDATION/TEST ni usar TEST
para ajustar el modelo. Para reentrenar, usar entrenar_modelo_fallguard_v3.py con
las mismas entradas y una carpeta --output nueva; ver --help. La reevaluación
offline no reproduce el tracking ni las reglas completas de confirmación.

UP-Fall público: https://sites.google.com/up.edu.mx/har-up/ . Citar Martínez-Villaseñor
et al. (2019), Sensors 19(9), 1988, DOI 10.3390/s19091988. La carpeta de entrega de
datasets documenta la selección exacta; no se redistribuyen sus imágenes originales.

## Construir el instalador

Requiere el entorno desktop, Inno Setup y el bootstrapper oficial WebView2 en las
rutas documentadas por packaging/VisionWarden.iss. No se entregan esas herramientas
descargadas. build_windows.ps1 acepta -FrontendPath y -PythonPath; sus valores por
defecto en esta copia apuntan a frontend y .venv del repositorio. El constructor
conserva la separación de programa y datos. Nunca incorporar perfiles personales.

## Alcance de datos y evidencias

Los ZIP propios contienen grabaciones personales de investigación y deben compartirse
con los evaluadores en acceso restringido. No equivalen a logs operativos de usuarios.
Los resultados y modelos son los usados en el informe; no se recrearon métricas para
la entrega. Consultar backend/INFORME-CAMBIOS-0.9.0-TESIS.md y los manifiestos de datos.

## Ajuste de herramientas en la copia académica

Vite de desarrollo se actualizó de 6.4.4 a 6.4.5 para corregir
GHSA-8g5g-mxqh-grgj. package-lock.json fija la revisión. La app original y el
instalador 0.9.0 no fueron modificados; el instalador sirve archivos estáticos,
no ejecuta el servidor de desarrollo Vite. Se repitieron pruebas y build React.
