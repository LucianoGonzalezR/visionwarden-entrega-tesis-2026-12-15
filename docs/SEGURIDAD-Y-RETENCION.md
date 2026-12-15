# Seguridad, privacidad y conservación de datos

La aplicación de escritorio abre FastAPI en 127.0.0.1 y un puerto libre. El proceso
crea la sesión local; las operaciones HTTP y el WebSocket validan la sesión y el
origen según su transporte. La cookie de sesión es HttpOnly y SameSite=Strict.
El cliente no guarda contraseñas de cámaras ni tokens de correo en el navegador.

Las credenciales RTSP y autorizaciones Gmail se protegen en Windows. SQLite guarda
referencias, configuración y eventos. Ver DATOS-SQLITE.md para todas las tablas,
columnas, claves primarias y claves foráneas del esquema actual.

El modo operativo normal no graba los videos de las cámaras ni genera CSV por
persona. El diagnóstico es explícito y separado. Los logs administrados tienen
rotación y límites de tamaño/antigüedad. Los videos de investigación son datasets
creados voluntariamente, separados de los datos de funcionamiento de instalaciones.

Los casos cerrados se eliminan automáticamente a los 60 días desde su detección.
Los pendientes se conservan hasta cerrarlos. Reconocer el aviso y cerrar un caso
son operaciones diferentes del estado físico de la persona.

Restablecer datos operativos detiene los recursos y elimina los datos por
categorías, con resultados parciales y reintento. Limpiar vista solo oculta los
avisos rápidos y conserva el historial. La instalación y las actualizaciones
conservan los datos del perfil; no se empaqueta el perfil personal del desarrollador.

La revisión de marca conserva acceso a bases existentes mediante un módulo de
compatibilidad. Las instalaciones nuevas usan visionwarden.sqlite3. No se copian
ni sobrescriben bases del usuario para actualizar el nombre de la aplicación.

Estas medidas están verificadas por pruebas de implementación; no constituyen
una certificación ni prometen borrado forense de archivos o de copias externas.
