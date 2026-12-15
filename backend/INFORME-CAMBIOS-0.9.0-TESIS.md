Actualización técnica de VisionWarden al 12 de diciembre de 2026. Comparación entre la entrega Windows 0.8.2, con Random Forest v2 y SMTP, y la entrega 0.9.0, con Random Forest v3 y Gmail OAuth2.

**Actualización del modelo de detección.** Se sustituyó el clasificador RF v2 por RF v3 para mejorar la diferenciación entre una caída y determinadas maniobras normales de acostarse en la cama. Se incorporaron nuevas grabaciones propias al entrenamiento junto con UP-Fall y el dataset propio original.

El nuevo conjunto contiene 45 tomas: 25 TRAIN, 10 VALIDATION y 10 TEST; comprende 18 caídas simuladas y 27 tomas normales de acostarse. El entrenamiento utilizó 5.796 ventanas TRAIN de los tres orígenes, equilibrando su peso total inicial. VALIDATION se utilizó para seleccionar el umbral; TEST no se utilizó para entrenar ni para ajustar posteriormente ese umbral.

RF v3 tiene 500 árboles y conserva las 170 características del contrato de entrada. El umbral pasó de 0,43 a 0,38. Se mantienen las ventanas de 1.500 ms, el paso de 250 ms y el ancho de procesamiento de 960 px. Ese paso temporal no representa los FPS recibidos por MediaPipe. Se conserva el modelo de pose y la arquitectura de seguimiento por cámara.

**Resultados comparativos registrados.** La evaluación offline del clasificador produjo estos resultados por toma:

| Conjunto TEST e indicador | RF v2 | RF v3 |
| --- | --- | --- |
| Propio nuevo: tomas de caída detectadas | 4/4 | 4/4 |
| Propio nuevo: tomas de acostarse con falsa alarma | 2/6 | 0/6 |
| Propio histórico: tomas de caída detectadas | 5/5 | 5/5 |
| Propio histórico: tomas normales con falsa alarma | 0/13 | 1/13 |
| UP-Fall: actuaciones de caída detectadas | 10/10 | 10/10 |

En UP-Fall, el F1 por ventana pasó de 0,9583 a 0,9362. La mejora específica sobre las nuevas maniobras de acostarse coexistió con pequeñas regresiones en los conjuntos históricos. Estos resultados no justifican afirmar una mejora universal o ausencia de falsos positivos.

La comparación es offline: no reproduce el seguimiento, los controles de calidad de pose ni la confirmación temporal de alertas del motor completo. Las nuevas tomas corresponden a una persona y una cámara; las ventanas se solapan. Los conjuntos históricos ya habían sido evaluados durante el desarrollo de v2. El TEST nuevo quedó reservado para v3. La evidencia no establece rendimiento sobre personas no vistas ni una precisión generalizable a cualquier entorno.

**Validación funcional en uso real.** El autor probó la v3 con el motor completo e informó una mejora clara sobre la maniobra de acostarse que originaba falsos positivos, manteniendo un comportamiento satisfactorio en los demás escenarios que ensayó. También confirmó una prueba conjunta satisfactoria de dos cámaras, IA, registro del evento, correo y desconexión/reconexión de una cámara. Esta observación se registra como evaluación cualitativa del autor; no añade porcentajes de precisión ni reemplaza la comparación offline. La prueba conjunta documentada corresponde a la fuente actualizada, antes de instalar el nuevo ejecutable final.

Las grabaciones MP4 y sus anotaciones pertenecen al proceso de investigación, permanecen separadas de los datos operativos y quedan fuera del instalador. El reentrenamiento no incorpora grabación permanente de video a la aplicación operativa.

**Sustitución del sistema de correo.** La entrega anterior usaba SMTP con STARTTLS y contraseña de aplicación protegida en Windows Credential Manager. La nueva entrega utiliza Gmail API por HTTPS con autorización OAuth2. En el asistente inicial, el usuario conecta la cuenta remitente desde el navegador del sistema y concede permiso para enviar correo. VisionWarden deja de solicitar una contraseña de aplicación para este flujo.

La autorización usa un cliente Google de escritorio, PKCE S256, un estado aleatorio y un receptor temporal en localhost. Los permisos solicitados son identificación de la cuenta, dirección de correo y envío mediante `gmail.send`; no se solicita lectura de la bandeja. La cuenta autorizada es la remitente. El destinatario se configura por separado y puede pertenecer a otro proveedor.

El refresh token queda en Windows Credential Manager. El access token, el código de autorización, el estado y el verificador PKCE permanecen en memoria. SQLite guarda metadatos y referencias, sin tokens ni contraseñas. Continúa sin cifrado propio y su protección depende también de los permisos del usuario Windows.

Se agregaron `gmail_oauth_settings`, para la cuenta, estado y referencia de credencial, y `gmail_credential_cleanup`, para eliminaciones pendientes. El estado del asistente utiliza la tabla existente `operational_state`. Las tablas y rutas SMTP se conservan por compatibilidad. Cancelar o fallar la migración mantiene la configuración anterior; ésta se retira después de conectar Google correctamente o al elegir expresamente continuar sin correo. Una falla de Gmail después de migrar no activa un envío alternativo por SMTP.

**Recuperación del correo y experiencia de uso.** Se agregó un aviso contextual para problemas de envío o autorización y un diálogo para reconectar sin borrar cámaras, historial ni destinatario. Los errores temporales se distinguen de una autorización que necesita renovarse. Una alerta urgente de caída tiene prioridad sobre el diálogo, conservando la autorización que estuviera en curso.

La interfaz consulta los metadatos locales del correo cada 15 segundos. Esa consulta no contacta con Google ni comprueba preventivamente la validez del token: los problemas de autorización se detectan al intentar enviar o renovar. También se incorporó `--configure-mail` para reabrir el asistente por mantenimiento, sin añadir una entrada permanente en el menú ni exigir un reset operativo. Un fallo del correo no detiene la detección ni la persistencia de eventos.

El mensaje conserva información de cámara, ubicación disponible, fecha/hora, confianza e identificador del evento. No adjunta imágenes, videos, keypoints o trayectorias. Se conserva la limitación de no disponer de una cola durable de reenvíos ni garantía de entrega al destinatario.

**Actualización de la distribución Windows.** Se generó el instalador 0.9.0 con React, FastAPI, Python y sus dependencias, MediaPipe, RF v3 y OAuth2. El usuario final puede abrir la aplicación desde su acceso directo sin instalar Python o Node ni ejecutar comandos. Se conserva el identificador de instalación para actualizar sobre la versión anterior y mantener los datos externos al programa.

El paquete incluye solamente los modelos y recursos aprobados. El RF se exporta sin metadatos de investigación; el modelo v2 y los originales de entrenamiento se conservan fuera de la distribución. No se incluyen `.env`, datasets, SQLite del usuario, contraseñas ni tokens. El cliente OAuth incluido identifica a la aplicación y no contiene una cuenta de usuario autorizada. La auditoría revisó 1.802 archivos sin encontrar archivos excluidos.

**Verificaciones realizadas.** Se distinguen los siguientes alcances:

- Backend: última suite completa con 304 pruebas aprobadas y una omitida; posteriormente se aprobaron 81 pruebas específicas de distribución, OAuth e integración. La ejecución específica es un subconjunto y no se suma como pruebas únicas adicionales.
- Frontend: 105 pruebas aprobadas y compilación de producción correcta.
- Ejecutable real: primer inicio, reinicio, mantenimiento del correo, interfaz, pantalla completa, carga de RF v3 y procesamiento sintético de MediaPipe. El flujo OAuth/PKCE y su transporte se construyeron sin contactar a Google.
- Instalación aislada: un clon del instalador con AppId propio y archivos idénticos verificó instalación, reinstalación, conservación de configuración y desinstalación conservando datos. No se alteraron el registro ni los accesos directos de la instalación habitual del autor.

El soporte multicámara, la separación de capturas y seguimiento por cámara, la IA global, la protección RTSP en WinVault, la sesión local de la API, la retención operativa y la pantalla completa ya existían. Se conservaron; no deben presentarse como funcionalidades incorporadas por primera vez en esta entrega.

**Estado de cierre y pendientes.** El desarrollo acordado y la generación del instalador 0.9.0 están completados, sin un bloqueo de código conocido en las verificaciones realizadas. Google muestra el proyecto OAuth en Producción, pero siguen pendientes la aprobación de marca y la revisión del permiso sensible de envío. Las páginas públicas auxiliares de presentación y privacidad no alojan la aplicación ni sus cámaras o eventos.

Además de Google, todavía no consta la aceptación final del instalador oficial sobre la instalación habitual y del correo real, incluido su funcionamiento después de reiniciar, desde ese nuevo exe. Se recomienda una prueba adicional en otra PC Windows sin entorno de desarrollo. La prueba aislada en esta misma PC no sustituye esos alcances. No se incorporaron firma Authenticode propia, actualizador automático ni activación de licencias.

Base documental: manifiestos de entrenamiento y comparación del 06/12/2026, confirmación funcional del autor y validación de distribución del 12/12/2026. Referencias locales: [validación 0.9.0](DESKTOP-0.9.0-VALIDATION.md), [contrato Gmail OAuth2](GMAIL-OAUTH2-CONTRACT.md), [métricas comparativas TEST](../evaluaciones_fallguard/v3_test_20261206_001/metricas_test_v2_vs_v3.json) y [reporte de distribución](../dist/desktop-validation-0.9.0.json).
