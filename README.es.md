<p align="center"><img src="assets/icon-256.png" width="128" alt="Icono de AirKeys Zero"></p>

<h1 align="center">AirKeys Zero</h1>

<p align="center">Convierte el <a href="https://docs.m5stack.com/en/CardputerZero">M5Stack CardputerZero</a> en un
<b>teclado Bluetooth, mando multimedia y ratón aéreo</b> inalámbrico para Windows (o cualquier PC).</p>

<p align="center"><a href="README.md">Read in English</a></p>

<p align="center">
  <img src="screenshot/es/keyboard.png" width="320" alt="Modo teclado">
  <img src="screenshot/es/mouse.png" width="320" alt="Modo ratón">
</p>

---

## Funciones

- Teclado, ratón y teclas multimedia por **Bluetooth Classic HID**. Windows lo empareja como
  cualquier teclado Bluetooth: no hace falta instalar nada en el PC.
- **Todas las teclas del CardputerZero**: letras, números, los símbolos de la capa Sym, la capa Fn
  (F1-F12, flechas, Inicio/Fin, RePág/AvPág, Insert/Supr, Impr Pant) y las teclas multimedia
  (reproducir/pausa, anterior/siguiente, volumen, silencio, brillo).
- **Respeta la distribución de teclado del PC**: los símbolos de la capa Sym salen bien tanto si
  Windows usa la distribución **Español** como **Inglés (EE. UU.)** (se elige en el menú).
- **Modo ratón** con varias formas de apuntar:
  - **Ratón aéreo** con el giroscopio BMI270: gira el Cardputer a los lados y levanta o baja el borde
    de arriba.
  - **Joystick por inclinación** con el acelerómetro, o simplemente con las **flechas** (con aceleración).
- Se reconecta solo al último PC en cuanto pulsas una tecla, como un teclado Bluetooth de verdad.
- Muestra el estado de la conexión, el Bloq Mayús del PC y la batería.
- Interfaz en **español e inglés** (según el idioma del sistema; se cambia en el menú).
- Ahorra batería: la pantalla se apaga tras el tiempo de inactividad del launcher (30 s por defecto) y
  cualquier tecla la enciende; el teclado y el ratón siguen funcionando con la pantalla apagada.

> **Extra:** una vez emparejado, Windows también puede ofrecer el CardputerZero como **altavoz**
> Bluetooth. Es el audio Bluetooth (A2DP) del propio CardputerZero, no de AirKeys. Si Windows cambia la
> salida de sonido a él, vuelve a elegir tu salida habitual en el icono del altavoz de la barra de tareas.

## Instalación

En el CardputerZero (imagen oficial, Debian 13 + APPLaunch), desde la Store o con el paquete:

```sh
sudo apt install ./airkeys-zero_0.1.1_all.deb
```

Después abre **AirKeys Zero** desde APPLaunch.

### Ajuste de Bluetooth (una sola vez)

Para hacer de teclado, AirKeys necesita los canales HID de Bluetooth, pero el plugin `input` de
`bluetoothd` (la parte que deja conectar teclados y ratones **al** CardputerZero) se los queda. El
paquete no cambia tu Bluetooth por su cuenta: la primera vez que abres AirKeys te lo explica y, si
pulsas Enter, te pide la contraseña de tu usuario del CardputerZero (sudo) y lo aplica.

- Qué cambia: `bluetoothd` arranca con `--noplugin=input` (un ajuste de systemd,
  `/etc/systemd/system/bluetooth.service.d/airkeys-zero.conf`). Mientras esté aplicado, los teclados,
  ratones y mandos Bluetooth *clásicos* no pueden conectarse al CardputerZero; los BLE sí.
- Para deshacerlo: en el menú de AirKeys (**Ajuste de Bluetooth**), con
  `sudo airkeys-zero-bluetooth disable` o desinstalando AirKeys Zero.
- Para aplicarlo a mano (por ejemplo por SSH): `sudo airkeys-zero-bluetooth enable`.

## Emparejar con Windows

1. Abre AirKeys Zero y acepta el ajuste de Bluetooth (solo la primera vez). Después pulsa
   **Ctrl+Alt+Esc** → **Emparejar un PC nuevo** → Enter (la primera vez el menú se abre solo).
2. En Windows: **Configuración → Bluetooth y dispositivos → Agregar dispositivo → Bluetooth**.
3. Elige **AirKeys Zero**. Listo: la pantalla mostrará *Conectado a &lt;tu PC&gt;*.

## Controles

| Dónde | Teclas | Acción |
| --- | --- | --- |
| Modo teclado o ratón | **Ctrl+Alt+M** | Cambiar entre teclado y ratón |
| Modo teclado o ratón | **Ctrl+Alt+Esc** | Menú (emparejar, reconectar, desconectar, movimiento, sensibilidad, distribución, idioma, olvidar, ajuste de Bluetooth, salir) |
| Modo teclado o ratón | **Ctrl+Alt+Q** | Salir de AirKeys Zero |
| Modo ratón | Mover el Cardputer | Ratón aéreo / inclinación (si está activado en el menú) |
| Modo ratón | Flechas (Fn+F/Z/X/C) o **F Z X C** sin Fn | Mover el puntero (con Mayús, movimiento fino) |
| Modo ratón | **Espacio** / **Enter** | Botón izquierdo (mantener para arrastrar) |
| Modo ratón | **V** / **B** | Botón derecho / central |
| Modo ratón | **E** / **D** | Rueda arriba / abajo |
| Modo ratón | **R** | Recentrar / recalibrar el sensor |
| Modo ratón | **Esc** | Volver al modo teclado |
| Menú | ↑↓ (Fn+F/X o F/X) · ←→ · Enter · Esc | Moverse, cambiar valores, elegir, volver |

## Documentación

- [Solución de problemas](docs/TROUBLESHOOTING.es.md): emparejar, reconectar, símbolos que salen mal,
  deriva del ratón, logs.
- [Contribuir](CONTRIBUTING.md) (en inglés): entorno de desarrollo, pruebas en el dispositivo, versiones.
- [Seguridad](SECURITY.md) (en inglés): modelo de emparejamiento, privilegios y cómo informar de fallos.
- [Historial de cambios](CHANGELOG.md) (en inglés).

## Cómo funciona

- `airkeys/app.py`: la app de pantalla. Captura el teclado del Cardputer, dibuja en el LCD, lee el IMU
  y envía informes HID al servicio por `/run/airkeys-zero/hid.sock` (solo grupo `input`).
- `airkeys/daemon.py`: servicio de systemd (usuario sin privilegios `airkeys-zero`). Registra el registro SDP de HID y un agente de
  emparejamiento en BlueZ (el agente solo mientras el modo emparejamiento está activo) y gestiona los
  canales L2CAP de HID.
- `airkeys/keymap.py`: códigos de tecla del CardputerZero → códigos HID, incluida la capa Sym y la
  traducción a distribución española/US. `airkeys/hidp.py`: descriptor HID, registro SDP y protocolo
  HIDP. `airkeys/motion.py`: algoritmos de ratón aéreo e inclinación.

## Compilar

```sh
python3 -m unittest discover -s tests     # tests (en cualquier sistema)
bash scripts/build-deb.sh                 # dist/airkeys-zero_<versión>_all.deb (necesita dpkg-deb)
```

Desde Windows, `scripts/deploy.ps1` copia el código al Cardputer, construye el paquete allí y lo
instala. GitHub Actions construye el `.deb` en cada push.

## Licencia

MIT. Ver [LICENSE](LICENSE).
