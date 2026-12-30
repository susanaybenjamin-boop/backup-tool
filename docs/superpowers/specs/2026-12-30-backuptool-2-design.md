# BackupTool 2 - diseno

Aprobado en conversacion el 2026-12-30.

## Por que
La 1.0 copia bien, pero no se fia uno de ella: el historial no se limpia, oculta fallos
parciales, no guarda versiones de lo modificado y no hay forma de restaurar.

## Que cambia
- **Motor propio en Python** (sin robocopy). Compara origen y copia, y sabe archivo a archivo
  que ha pasado. Antes de sustituir o borrar algo en la copia lo MUEVE a `_historial`
  (mismo disco: instantaneo y sin gastar espacio extra).
- **Versiones por dias** (30 por defecto) con un tope en GB. Como mucho una version por hora
  y archivo. Los archivos vivos de una base de datos no se versionan.
- **Resultado honesto**: correcto / con avisos / error, con la lista de archivos.
- **Freno**: si un origen aparece vacio de golpe no se borra nada de su copia.
- **Un solo automatismo**: el vigilante. La tarea de cada 5 minutos desaparece.
- **Permisos una vez**: al guardar se pide UAC y se registran dos tareas de Windows
  (vigilante al iniciar sesion y actualizador como SYSTEM). No se vuelve a pedir.
- **Actualizacion como BENJAGEST**: GitHub Releases; el actualizador descarga el solo el
  instalador oficial (no acepta rutas), verifica SHA-256, instala en silencio y deja log.
- **Interfaz** CustomTkinter: Inicio, Carpetas, Restaurar, Actividad, Ajustes. Recuerda la
  pantalla, se adapta a la escala y cambia de distribucion segun el ancho.

## Alternativas descartadas
- Mantener robocopy: no permite versionar sin una segunda pasada ni saber que archivo fallo.
- PySide6: mas potente, pero multiplica el tamano del instalador.
- Tareas con el usuario elevado en vez de SYSTEM: no sirve para cuentas estandar.

## Fuera de alcance
Nube, cifrado, cuentas, copia de archivos bloqueados mediante VSS.
