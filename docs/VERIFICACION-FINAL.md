# Verificación final — VisionWarden 0.9.1

Fecha: 15/12/2026. Revisión de entrega con interfaz en español de Argentina.

## Implementado

- Código del producto organizado y nombres de archivos VisionWarden.
- Prototipos v1/v2, scripts manuales sueltos y plantillas transitorias retirados de la entrega.
- Cadena de investigación v3 y pruebas automatizadas conservadas en carpetas propias.
- Interfaz completa en español: inicio, panel, cámaras, RTSP, historial, estados,
  avisos, errores, textos de ayuda, navegación, fechas y confirmación nativa de cierre.
- Misma identidad de instalación Windows para actualizar conservando el perfil.
- Recursos del producto: MediaPipe Pose Landmarker Full y Random Forest v3.
- Evaluación final v3 independiente; no requiere entregar el modelo v2.

## Verificado

- Backend completo: 311 pruebas aprobadas, una omitida; advertencia existente de Starlette/httpx.
- Frontend: 105 pruebas aprobadas y compilación correcta con Vite 6.4.5.
- Recorrido visual con un perfil vacío: inicio, panel, editor RTSP, configuración,
  historial y menú en es-AR, sin desbordamiento horizontal a 1280 px.
- Ejecutable congelado: inicio nuevo, recarga sin repetir asistente, pantallas
  traducidas, menú, pantalla completa nativa, Escape, diálogo de cierre y ausencia
  de desbordamiento en la ventana de validación.
- En el ejecutable se cargaron RF v3 (500 árboles, 170 características, umbral 0,38)
  y MediaPipe; se ejecutó detección sobre un frame vacío de prueba. Ancho máximo: 960 px.
- La evaluación offline final v3 reproduce exactamente las métricas por dominio
  y por actividad de la evaluación original. No hubo reentrenamiento ni ajuste con TEST.
- Los videos y datos originales de los ZIP conservan sus bytes y hashes; los nombres
  de las carpetas de entrega usan VisionWarden. El modelo v2 no está en los ZIP finales.
- Auditoría de código sin hallazgos bloqueantes; las cuatro IP detectadas son ejemplos
  de la interfaz de demostración y del campo de configuración.

## Alcance

Las pruebas de esta revisión no usaron cámaras físicas ni enviaron correo real.
La prueba conjunta de dos cámaras, IA, historial, Gmail y reconexión fue confirmada
por el autor en la revisión anterior. La validación del ejecutable usa un perfil
independiente y no modifica la instalación ni las credenciales habituales.

La revisión de marca/permisos de Google permanece pendiente. UP-Fall se entrega
mediante los derivados utilizados, el inventario exacto y la referencia oficial;
coordinación debe aceptar ese formato o indicar otra forma de acceso a los originales.
Las grabaciones propias contienen personas/interiores y se comparten de forma restringida.

Los respaldos locales no forman parte de GitHub ni de los ZIP finales. El código
reconoce nombres internos históricos únicamente para conservar acceso a instalaciones
existentes; las instalaciones nuevas usan los nombres actuales.
