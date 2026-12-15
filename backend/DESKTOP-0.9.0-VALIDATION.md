# VisionWarden 0.9.0 — RF v3 y Gmail OAuth2

12/12/2026. Entrega Windows x64 construida y validada en el alcance indicado.

## Cambios de producto

- El paquete selecciona el Random Forest v3 aprobado por el autor, con 500 árboles,
  170 features y umbral 0,38. Conserva ventanas de 1500 ms, cadencia mínima de
  inferencia de 250 ms y ancho de procesamiento de 960 px.
- El asistente inicial usa autorización Google OAuth2 para la cuenta remitente.
  El destinatario sigue en Detection Settings y puede pertenecer a otro proveedor.
  No se distribuye una cuenta autorizada ni un token de usuario.
- La revisión contextual del correo permite recuperar una autorización inválida
  sin restablecer cámaras o historial. Las alertas de caída tienen prioridad sobre
  el diálogo. `--configure-mail` permite reabrir el asistente por mantenimiento.
- Se conserva el AppId del instalador para actualizar una instalación existente.
  Los datos siguen en `%LOCALAPPDATA%\VisionWarden` y los secretos en Windows
  Credential Manager, separados de los archivos del programa.

## Evidencia de fuente

La suite completa previa a la numeración de esta entrega aprobó 304 pruebas y
omitió una. Tras actualizar versión y ampliar el smoke del ejecutable, las 81
pruebas específicas de distribución, OAuth, integración y lanzador aprobaron.
React aprobó 105 pruebas y su compilación de producción.

El usuario confirmó en esta conversación que realizó satisfactoriamente el
conjunto de dos cámaras, IA, evento en historial, correo y desconexión/reconexión
de una cámara usando la fuente actualizada. Esta confirmación no equivale a una
captura independiente de cada paso ni a una prueba del instalador siguiente.
Registro: `.validation_reports/user-integration-confirmation-20261212.json`.

## Estado de construcción y validación del ejecutable

| Comprobación de 0.9.0 | Resultado |
| --- | --- |
| PyInstaller e Inno Setup | Compilación correcta; instalador de 147.807.489 bytes |
| Auditoría de distribución | 1.802 archivos; cero archivos excluidos; hashes coincidentes con el manifiesto |
| Entradas y modelos | Hashes de staging verificados; pose original conservada y RF v3 exportado sin metadatos de investigación |
| Paridad del RF exportado | Mismas features, umbral y probabilidades en tres vectores sintéticos |
| Primer inicio real del exe | React/WebView2, sesión API, cero cámaras, IA STOPPED y asistente de 760 px |
| OAuth dentro del exe | Cliente público válido, flujo PKCE S256 y transporte construidos sin red, navegador ni autorización de usuario |
| Modelos dentro del exe | RF v3, 500 árboles, 170 features, umbral 0,38, ancho 960; MediaPipe inicializó y procesó imagen sintética |
| Interfaz nativa | Pantalla completa sin barra y restauración con Esc; sin menú permanente de remitente |
| Reinicio del exe | Conservó el asistente completado; `--configure-mail` lo reabrió por solicitud explícita |
| Instalación aislada | Instaló los 1.802 archivos con hashes idénticos al paquete revisado |
| Reinstalación y reinicio | Conservaron SQLite, marcador de destinatario y configuración inicial completada |
| Mantenimiento del correo | La reapertura explícita conservó el marcador de destinatario |
| Desinstalación aislada | Retiró el programa y registro de QA; conservó los datos temporales |
| Instalación habitual del usuario | Su clave de desinstalación y accesos directos conservaron sus hashes; no se actualizó ni desinstaló |

Los procesos de validación funcionaron con Python/Node retirados del PATH y sin
PYTHONPATH/PYTHONHOME. La prueba de instalación utiliza un clon de Inno con AppId
exclusivo, carpeta propia y sin accesos directos ni apertura posterior automática.
Conserva el mismo payload y código de prerrequisitos del instalador oficial.
No se ejecutó el AppId oficial sobre la instalación del usuario. WebView2 ya
estaba presente; no se forzó su reinstalación ni una descarga.

No se usaron cámaras, autorización real de Google o envíos de correo en la QA
automática del ejecutable. La prueba real del conjunto corresponde a la fuente
y fue confirmada por el usuario, como se distingue en la sección anterior.

Evidencia de máquina: `dist/desktop-validation-0.9.0.json`,
`dist/windows/release-audit.json`,
`packaging/.build/frozen-validation-090-ba2e6c14/` y
`packaging/.build/install-validation-090-ef15dcc2/report.json`.
La evidencia previa de 0.8.2 se conservó y se verificó que su instalador mantiene
el hash registrado antes de esta construcción.

## Google y límites

El proyecto OAuth figura en Producción, con marca y permiso sensible pendientes
de revisión por Google. La aprobación externa no se obtiene al compilar el exe.
Las páginas públicas auxiliares no alojan la aplicación, cámaras ni eventos.

Una validación en esta PC Windows con perfil temporal no sustituye una segunda
PC limpia. La actualización de la instalación habitual y el envío real desde
el nuevo ejecutable requieren comprobarse después de instalarlo. No se añaden
firma Authenticode propia, actualizador automático ni activación de licencias.

## Respaldo y artefactos

El paquete 0.8.2 anterior y las fuentes afectadas están respaldados en
`backups/desktop-pre-090-c84ce6ec/`. Los instaladores 0.8.x se conservaron.
La salida es `dist/installer/VisionWarden-Setup-0.9.0-x64.exe`.
Su SHA256 es `2ee97438416bc3f0fdfbf9d13f7580c5a2b27e0b2d255cb6028c220b0aceddf9`;
se conserva también en el archivo `.exe.sha256` contiguo.

Contrato de correo vigente: [GMAIL-OAUTH2-CONTRACT.md](GMAIL-OAUTH2-CONTRACT.md).
