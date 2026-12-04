<p align="center"><img src="assets/icon-256.png" width="128" alt="Icono de AirKeys Zero"></p>

<h1 align="center">AirKeys Zero</h1>

<p align="center">Convierte el <a href="https://docs.m5stack.com/en/CardputerZero">M5Stack CardputerZero</a> en un
<b>teclado Bluetooth, mando multimedia y ratón aéreo</b> inalámbrico para PC con Windows y Linux (macOS aún no).</p>

<p align="center"><a href="README.md">Read in English</a></p>

<p align="center">
  <img src="screenshot/es/keyboard.png" width="320" alt="Modo teclado">
  <img src="screenshot/es/mouse.png" width="320" alt="Modo ratón">
</p>

---

## Funciones

- Teclado, ratón y teclas multimedia por **Bluetooth Classic HID**. Los PC con Windows y Linux lo
  emparejan como cualquier teclado Bluetooth: no hace falta instalar nada en el PC.
- **Todas las teclas del CardputerZero**: letras, números, los símbolos de la capa Sym, la capa Fn
  (F1-F12, flechas, Inicio/Fin, RePág/AvPág, Insert/Supr, Impr Pant) y las teclas multimedia
  (reproducir/pausa, anterior/siguiente, volumen, silencio, brillo).
- **Respeta la distribución de teclado del PC**: los símbolos de la capa Sym salen bien tanto si el
  PC usa la distribución **Español** como **Inglés (EE. UU.)** (se elige en el menú), con Windows o
  con Linux. Al emparejar cada PC dices qué sistema usa y AirKeys lo recuerda (menú: **Sistema del
  PC**).
- **Modo ratón** con varias formas de apuntar:
  - **Ratón aéreo** con el giroscopio BMI270: gira el Cardputer a los lados y levanta o baja el borde
    de arriba.
  - **Joystick por inclinación** con el acelerómetro, o simplemente con las **flechas** (con aceleración).
- Se reconecta solo al último PC en cuanto pulsas una tecla, como un teclado Bluetooth de verdad.
- Si el chip Bluetooth del CardputerZero deja de responder, AirKeys se da cuenta en segundos mientras
  escribes (en un minuto como mucho si la conexión está sin uso), también con un PC conectado, y lo
  reinicia ella sola, como mucho dos veces por hora, o te lo ofrece ([Solución de problemas](docs/TROUBLESHOOTING.es.md#airkeys-deja-de-escribir-o-no-conecta-el-chip-bluetooth-no-responde)).
- **Coexistencia WiFi/Bluetooth, activada de serie**: el WiFi y el Bluetooth del CardputerZero
  comparten una sola radio, y AirKeys hace que se turnen, así que el Bluetooth va mucho más estable
  con el WiFi encendido ([detalles](#coexistencia-wifibluetooth)). Se puede quitar desde el menú.
- Muestra el estado de la conexión, el Bloq Mayús del PC y la batería.
- Interfaz en **español e inglés** (según el idioma del sistema; se cambia en el menú).
- Ahorra batería: la pantalla se apaga tras el tiempo de inactividad del launcher (30 s por defecto) y
  cualquier tecla la enciende; el teclado y el ratón siguen funcionando con la pantalla apagada.
- Te avisa cuando la Store tiene una versión nueva y la instala por ti, si quieres
  (mira [Actualizaciones y privacidad](#actualizaciones-y-privacidad)).

> **Extra:** una vez emparejado, el PC también puede ofrecer el CardputerZero como **altavoz**
> Bluetooth. Es el audio Bluetooth (A2DP) del propio CardputerZero, no de AirKeys. Si el PC cambia la
> salida de sonido a él, vuelve a elegir tu salida habitual (en Windows, en el icono del altavoz de la
> barra de tareas; en Linux, en la configuración de sonido). Ese sonido comparte el chip de radio del
> CardputerZero con AirKeys y con el WiFi. Con la [coexistencia WiFi/Bluetooth](#coexistencia-wifibluetooth)
> quitada, el sonido del PC por el CardputerZero bloqueó el chip Bluetooth en pocos minutos en
> nuestras pruebas; con ella activada (como viene de serie), no.

## Instalación

En el CardputerZero (imagen oficial, Debian 13 + APPLaunch), desde la Store o con el paquete:

```sh
sudo apt install ./airkeys-zero_0.2.2_all.deb
```

Después abre **AirKeys Zero** desde APPLaunch.

Al instalarla o actualizarla también se activa la [coexistencia WiFi/Bluetooth](#coexistencia-wifibluetooth)
en el chip de radio del CardputerZero; AirKeys te lo cuenta una vez, en una pantalla, la primera vez
que la abres con la coexistencia ya aplicada.

¿Vienes de la 0.1.1? Actualízala desde la app Store (**Installed → AirKeys Zero**, Enter y después
**7**): la 0.1.1 no puede actualizarse sola. Las versiones siguientes también se pueden instalar
desde el propio menú de AirKeys.

### Ajuste de Bluetooth (una sola vez)

Para funcionar como teclado del PC, AirKeys necesita los canales de teclado (HID) del Bluetooth
clásico, pero el plugin `input` de `bluetoothd` (la parte que deja conectar teclados y ratones
**al** CardputerZero) se los queda. El paquete no cambia tu Bluetooth por su cuenta: la primera vez
que abres AirKeys, su pantalla **Preparar el Bluetooth** te lo explica y, si pulsas Enter, AirKeys
hace el cambio mediante sudo. Solo hace falta una vez.

- Contraseña: en un CardputerZero de serie, el asistente de configuración de la imagen deja que tu
  usuario use sudo sin contraseña, así que AirKeys no te pide nada. Si tu usuario necesita
  contraseña para sudo, AirKeys te pide la de tu usuario del CardputerZero.
- Qué cambia: `bluetoothd` arranca con `--noplugin=input` (un ajuste de systemd,
  `/etc/systemd/system/bluetooth.service.d/airkeys-zero.conf`). Mientras esté aplicado, los
  teclados, ratones y mandos Bluetooth *clásicos* no pueden conectarse al CardputerZero; los BLE sí,
  y el audio Bluetooth no cambia.
- Hasta que se hace el ajuste, el servicio de AirKeys lo espera y la app muestra *Falta el ajuste de
  Bluetooth*.
- Para deshacerlo: en el menú de AirKeys (**Ajuste de Bluetooth**), con
  `sudo airkeys-zero-bluetooth disable` o desinstalando AirKeys Zero.
- Para aplicarlo a mano (por ejemplo por SSH): `sudo airkeys-zero-bluetooth enable`.

## Emparejar con un PC

1. Abre AirKeys Zero y acepta el ajuste de Bluetooth (solo la primera vez). Después pulsa
   **Ctrl+Alt+Esc** → **Emparejar un PC nuevo** → Enter (la primera vez el menú se abre solo).
2. Elige el sistema que usa el PC nuevo, **Windows** o **Linux** (↑↓ y Enter). AirKeys muestra los
   pasos para ese sistema y queda visible durante 3 minutos. Si te equivocas, se corrige luego en el
   menú (**Sistema del PC**).
3. En el PC, añade un dispositivo Bluetooth como se explica abajo y elige **AirKeys Zero**. Listo: la
   pantalla mostrará *Conectado a &lt;tu PC&gt;* y, en modo teclado, el sistema del PC.

### Windows

**Configuración → Bluetooth y dispositivos → Agregar dispositivo → Bluetooth** y después
**AirKeys Zero**.

### Linux

- **GNOME** (Ubuntu, Fedora, Debian…): **Configuración → Bluetooth**. AirKeys Zero aparece en la
  lista mientras esa página está abierta; haz clic en él.
- **KDE Plasma**: **Preferencias del sistema → Bluetooth → Emparejar dispositivo…** (en Plasma 5:
  **Añadir nuevo dispositivo**) y después **AirKeys Zero**.
- Escritorios que usan **Blueman** (Xfce, MATE…): **Gestor de Bluetooth → Buscar**; después, con el
  botón derecho sobre **AirKeys Zero**, **Emparejar** y **Confiar**.
- En un terminal, con `bluetoothctl`. Ábrelo y escribe:

  ```
  power on
  agent on
  default-agent
  scan on
  ```

  Espera a que aparezca `AirKeys Zero` con su dirección (aquí `XX:XX:XX:XX:XX:XX`) y luego:

  ```
  scan off
  pair XX:XX:XX:XX:XX:XX
  trust XX:XX:XX:XX:XX:XX
  connect XX:XX:XX:XX:XX:XX
  ```

  Responde `yes` si te pide confirmación. `trust` permite que AirKeys se reconecte solo más adelante
  (GNOME y KDE lo hacen por ti).

Después comprueba que la **Distribución del PC** del menú de AirKeys coincide con la del PC: mira
[Distribuciones de teclado](#distribuciones-de-teclado).

### Arranque dual (Windows y Linux en el mismo PC)

Los dos sistemas usan la misma dirección Bluetooth del PC, pero cada uno guarda su propio
emparejamiento, así que AirKeys solo puede estar emparejado con uno de ellos a la vez. Para cambiar:
con el sistema actual conectado, elige **Olvidar este PC** en el menú de AirKeys (ese sistema también
borra el emparejamiento), arranca el otro sistema y vuelve a emparejar con **Emparejar un PC nuevo**,
eligiendo su sistema. Repítelo cada vez que cambies.

## Distribuciones de teclado

En el menú de AirKeys pon **Distribución del PC** en la distribución con la que escribe el PC:
**Español (España)** o **Inglés (EE. UU.)**. Es un único ajuste para todos tus PC. Las letras y los
números funcionan con cualquier distribución; solo dependen de ella los símbolos de la capa Sym.

En Linux:

- **Español (España)** en AirKeys corresponde a la distribución de Linux *Español* o *Español
  (Windows)*. Con *Español (tilde muerta)* o *Español (sin teclas muertas)*, `~` sale con un espacio
  de más detrás, y con *Español (sin teclas muertas)* también `^` y `` ` ``.
- **Inglés (EE. UU.)** corresponde a *Inglés (EE. UU.)*. La variante internacional con teclas
  muertas no está soportada, igual que en Windows.
- AltGr tiene que seguir en la tecla Alt derecha, como viene de serie: con una opción como *Alt
  derecho nunca elige el tercer nivel*, los símbolos que necesitan AltGr salen mal.

### € y otros símbolos con AltGr

El CardputerZero no tiene tecla AltGr. Con la distribución española, **Ctrl+Alt** hace de AltGr:
Windows lo hace por su cuenta y en Linux lo hace AirKeys para estas teclas.

| Teclas | Escribe |
| --- | --- |
| Ctrl+Alt+E o Ctrl+Alt+5 | `€` |
| Ctrl+Alt+6 | `¬` |
| Ctrl+Alt+1 | `\|` |
| Ctrl+Alt+2 | `@` |
| Ctrl+Alt+3 | `#` |
| Ctrl+Alt+4 | `~` (tecla muerta: pulsa Espacio después) |

`€` y `¬` no están en la capa Sym; los demás sí. Los demás atajos con Ctrl+Alt (Ctrl+Alt+T,
Ctrl+Alt+Supr, Ctrl+Alt+flechas…) llegan al PC sin cambios.

## Controles

| Dónde | Teclas | Acción |
| --- | --- | --- |
| Modo teclado o ratón | **Ctrl+Alt+M** | Cambiar entre teclado y ratón |
| Modo teclado o ratón | **Ctrl+Alt+Esc** | [Menú](#menú) |
| Modo teclado o ratón | **Ctrl+Alt+Q** | Salir de AirKeys Zero |
| Modo ratón | Mover el Cardputer | Ratón aéreo / inclinación (si está activado en el menú) |
| Modo ratón | Flechas (Fn+F/Z/X/C) o **F Z X C** sin Fn | Mover el puntero (con Mayús, movimiento fino) |
| Modo ratón | **Espacio** / **Enter** | Botón izquierdo (mantener para arrastrar) |
| Modo ratón | **V** / **B** | Botón derecho / central |
| Modo ratón | **E** / **D** | Rueda arriba / abajo |
| Modo ratón | **R** | Recentrar / recalibrar el sensor |
| Modo ratón | **Esc** | Volver al modo teclado |
| Menú | ↑↓ (Fn+F/X o F/X) · ←→ · Enter · Esc | Moverse, cambiar valores, elegir, volver |
| Menú | Mantener **Esc** 3 s | Salir de AirKeys Zero |

### Menú

| Opción | Qué hace |
| --- | --- |
| **Actualizar a X** | Solo si hay una versión nueva de AirKeys: la instala ([Actualizaciones y privacidad](#actualizaciones-y-privacidad)) |
| **Reiniciar chip Bluetooth** | Solo si el chip Bluetooth no responde y AirKeys no ha podido reiniciarlo sola |
| **Emparejar un PC nuevo** | Elegir Windows o Linux y emparejar un PC |
| **Reconectar** | Volver a conectar con el último PC |
| **Ratón por movimiento** | Cómo apunta el modo ratón: Aire (giroscopio), Inclinar o No (solo teclas) |
| **Sensibilidad** | Velocidad del puntero, de 1 a 10 |
| **Invertir ejes** | No, X, Y o X+Y |
| **Distribución del PC** | Español (España) o Inglés (EE. UU.): la distribución con la que escriben tus PC (un ajuste para todos) |
| **Sistema del PC** | Windows o Linux, para el PC conectado (o, si no hay, el último); cada PC guarda el suyo |
| **Idioma** | Español o inglés |
| **Desconectar** | Deja que se conecte otro PC ya emparejado |
| **Olvidar este PC** | Quita el PC conectado (o, si no hay, el último); si está conectado, también borra el emparejamiento |
| **Buscar actualizaciones** | Enter busca ahora; ←→ pone la búsqueda automática en *Auto* o *No* |
| **Coexistencia WiFi/BT** | Solo con el WiFi integrado del CardputerZero: *Sí* (de serie), *No* o *Pendiente* (aún no se aplica). Enter la quita (pregunta antes) o la vuelve a activar ([Coexistencia WiFi/Bluetooth](#coexistencia-wifibluetooth)) |
| **Ajuste de Bluetooth** | Aplicar o deshacer el ajuste de Bluetooth |
| **Salir de AirKeys** | Cerrar AirKeys Zero (mantener Esc 3 s en cualquier punto del menú hace lo mismo) |

## Coexistencia WiFi/Bluetooth

El WiFi y el Bluetooth del CardputerZero son un mismo chip (un CYW43439), con una sola radio y una
sola antena. La *coexistencia* es el ajuste del propio chip que hace que los dos se turnen esa radio.
El archivo de ajustes del chip (NVRAM) que Raspberry Pi da para el Compute Module 0 con este chip, que
es el que usa el CardputerZero, la trae desactivada (`btc_mode=0`), a diferencia de sus archivos para
las demás placas Raspberry Pi con chips 4343x/43455, que la activan. Sin ella, cuando el WiFi está
ocupado, las tramas Bluetooth llegan corruptas: el ratón aéreo va a tirones, el sonido que se envía al
CardputerZero se entrecorta y el chip Bluetooth puede bloquearse.

Lo que medimos en un CardputerZero (diciembre de 2026), con el PC enviando su sonido al CardputerZero
y el WiFi integrado conectado en 2,4 GHz:

- **Tramas Bluetooth corruptas**: 17 y 117 en dos pruebas de 5 minutos, y 1634 en una de 60 minutos,
  con la coexistencia quitada; 0 en cada una de esas mismas pruebas con ella activada.
- **Bloqueos**: sin ella, al cambiar la salida de sonido del PC al CardputerZero, el chip Bluetooth
  se bloqueó en menos de 4 minutos. Con ella, el chip no se bloqueó en nuestras pruebas, y el sonido
  del PC sonaba por el CardputerZero mientras el teclado y el ratón aéreo seguían funcionando.
- **WiFi**: siguió funcionando con normalidad en esas pruebas, con las mismas pérdidas de paquetes
  y sin ninguna desconexión.

Por eso AirKeys la activa ella sola, y te lo dice una vez, en una pantalla, la primera vez que la
abres con la coexistencia ya aplicada. Un pequeño servicio en segundo plano, `airkeys-zero-coex`, la
mantiene activada, también con la app cerrada: la comprueba al arrancar, unos 2 segundos después de
que el WiFi se conecte o se caiga, y cada 30 segundos a 2 minutos, y solo vuelve a poner lo que haya
cambiado. No es root: funciona con el mismo usuario `airkeys-zero` que el servicio Bluetooth, con un
único permiso especial (`CAP_NET_ADMIN`), y su código solo lee y cambia tres valores del chip:
`btc_mode` = 1, `btc_params` 1 = 30000 y `btc_params` 8 = 20000 (los que usa Raspberry Pi en sus
demás placas). El WiFi sigue conectado mientras cambian, y no se guarda nada de forma permanente: el
chip los olvida cuando el CardputerZero se reinicia y el servicio los vuelve a poner. Cómo está
protegido: [SECURITY.md](SECURITY.md#wifibluetooth-coexistence) (en inglés).

- **Solo el WiFi integrado.** El servicio solo actúa sobre el chip WiFi propio del CardputerZero (un
  CYW43439 con el driver `brcmfmac`, por SDIO). En otro hardware no hace nada y la opción del menú no
  aparece. Un adaptador WiFi USB nunca se toca.
- **Con el WiFi apagado o sin conectar**, el menú dice *Sí* con *Se aplica cuando el WiFi integrado
  se conecte.*: el chip solo conserva dos de los valores si se ponen con el WiFi conectado, así que
  el servicio los pone en cuanto se conecta. (Si el WiFi está conectado y el chip sigue sin
  aceptarlos, la opción dice *Pendiente* con *Aún no se aplica: lo sigue intentando.*)
- **Si el chip ya tiene la coexistencia activada** (puesta a mano o en un futuro archivo de ajustes
  del chip), AirKeys no la toca, y el menú dice *El chip WiFi ya la tiene activada.*
- **Para quitarla**, en el menú: **Coexistencia WiFi/BT** → Enter → *¿Quitar la coexistencia?* →
  Enter. Igual que el ajuste de Bluetooth, se hace mediante sudo (sin contraseña en un CardputerZero
  de serie). El chip recupera al momento sus propios valores y el servicio deja de arrancar. Enter
  sobre la opción (que ahora dice *No*) la vuelve a activar. Si en ese momento el chip no puede
  recuperar sus valores, AirKeys dice *Quitada; del todo al reiniciar*: el servicio ya no vuelve a
  arrancar y el chip recupera sus propios valores cuando el CardputerZero se reinicia.
- En un terminal: `sudo airkeys-zero-bluetooth coex-off` y `sudo airkeys-zero-bluetooth coex-on`.
  `airkeys-zero-bluetooth coex-status` (sin sudo) muestra lo último que dijo el servicio, por ejemplo
  `WiFi/BT coexistence: on since 21:04 (1/30000/20000)`.
- Al desinstalar AirKeys, o al volver a una versión anterior a la 0.2.1, el chip también recupera
  sus propios valores, y se olvida que la quitaste: al reinstalarla (o al volver a actualizar más
  adelante) se activa de nuevo, y AirKeys te lo vuelve a contar una vez.

AirKeys sigue vigilando el chip Bluetooth y lo reinicia ella sola si se bloquea
([Solución de problemas](docs/TROUBLESHOOTING.es.md#airkeys-deja-de-escribir-o-no-conecta-el-chip-bluetooth-no-responde)):
con la coexistencia activada el chip no se bloqueó en nuestras pruebas, pero esa red de seguridad se
mantiene.

## Actualizaciones y privacidad

AirKeys puede avisarte cuando la Store de CardputerZero tiene una versión nueva e instalarla por ti.

- **Búsqueda automática** (**Buscar actualizaciones**: *Auto*, la opción por defecto): mientras
  AirKeys está abierta, como mucho una vez al día, consulta la lista pública de apps de la Store. Si
  hay una versión más reciente de AirKeys, la cabecera muestra una marca verde **↑ X**, sale un aviso
  una sola vez y aparece **Actualizar a X** al principio del menú. Con AirKeys cerrada no se
  comprueba nada.
- **Buscar ahora**: Enter sobre **Buscar actualizaciones** (también con la búsqueda automática en
  *No*).
- **Actualizar**: Enter sobre **Actualizar a X** y otra vez Enter. AirKeys vuelve a consultar la
  Store, descarga el paquete, lo comprueba y lo instala; después se reinicia sola y dice
  *Actualizado a X*. Si sudo necesita tu contraseña, AirKeys te pide la de tu usuario del
  CardputerZero, como en el ajuste de Bluetooth (en un CardputerZero de serie no hace falta).
  Una barra muestra cuánto lleva la actualización entera, con su porcentaje, y encima lo que está
  haciendo. Mientras tanto no puedes escribir en el PC; no apagues el CardputerZero. Con menos del 15 % de
  batería (y sin cargar) te pide que lo cargues antes.
- **Desactivarlo**: selecciona **Buscar actualizaciones** y pulsa ← o → hasta que diga *No*.
  AirKeys ya no se conecta a internet por su cuenta.
- Siempre puedes actualizar desde la app Store: **Installed → AirKeys Zero**, Enter y después **7**.
  Si la Store tiene una AirKeys más reciente que AirKeys no puede instalar por sí misma, el menú
  muestra **AirKeys X está en la Store** en vez de **Actualizar a X**: actualízala allí.

**Privacidad.** Internet solo se usa para comprobar si la Store de CardputerZero tiene una versión
más reciente de AirKeys: se descarga la lista pública de apps de la Store (unos 0,3 MB) por HTTPS
desde los servidores de la Store (o su réplica en China), como mucho una vez al día mientras AirKeys
está abierta (si falla, se vuelve a intentar una hora después), o cuando lo compruebas a mano. Si
eliges actualizar, AirKeys vuelve a leer la lista, descarga el paquete nuevo de los archivos
oficiales de versiones de la Store (en GitHub o en su réplica en China) y lo comprueba antes de
instalarlo. No se envía nada de lo que escribes, ningún dato de cuenta ni identificador del
dispositivo, ni nada sobre tu PC. Puedes desactivar la comprobación en el menú, y el código es
abierto.

En detalle: la lista de apps viene de `https://cardputer.cc/generated/registry.json` o de la réplica
de la Store en China (que se prueba primero si la zona horaria del CardputerZero es de China y, si
no, solo cuando la primera falla); el paquete viene de los archivos de versiones de la Store en
GitHub o de esa misma réplica. Cada petición es una descarga HTTPS normal que solo se identifica
como `AirKeys-Zero/<versión>`; como en cualquier descarga, esos servidores ven tu dirección IP. El
servicio Bluetooth (`airkeysd`) no tiene ningún acceso a la red. Cómo se comprueba el paquete antes
de instalarlo, y por qué no conviene añadir una regla de sudoers que deje ejecutar
`airkeys-zero-update` sin contraseña: [SECURITY.md](SECURITY.md#in-app-updates) (en inglés).

## Desinstalar

- Desde la app Store: **Installed → AirKeys Zero**, Enter y después **8** (eliminar).
- O en un terminal: `sudo apt remove airkeys-zero`.

Si se había hecho el ajuste de Bluetooth, al desinstalar AirKeys se deshace (los teclados y ratones
Bluetooth clásicos vuelven a poder conectarse al CardputerZero) y el Bluetooth se reinicia una vez,
así que los demás dispositivos Bluetooth se desconectan un momento. Se quedan, incluso tras
`sudo apt purge airkeys-zero`: `/var/lib/airkeys-zero` (los PC emparejados con AirKeys y su
sistema), `~/.config/airkeys-zero` (tus ajustes y las notas de la búsqueda de actualizaciones) y el
usuario de sistema `airkeys-zero` (Debian conserva los usuarios de sistema de los paquetes
desinstalados). Para borrar los dos primeros: `sudo rm -r /var/lib/airkeys-zero` y
`rm -r ~/.config/airkeys-zero`. Quita también **AirKeys Zero** de la configuración Bluetooth de tus PC.

Al desinstalar AirKeys también se para su servicio de coexistencia, el chip de radio recupera sus
propios valores de coexistencia WiFi/Bluetooth (si en ese momento no puede, los recupera cuando el
CardputerZero se reinicia) y se borran los archivos del servicio, incluida la marca de *quitada*
`/etc/airkeys-zero/coex-off` si habías quitado la coexistencia.

## Documentación

- [Solución de problemas](docs/TROUBLESHOOTING.es.md): emparejar (Windows y Linux), reconectar,
  símbolos que salen mal, el chip Bluetooth, la coexistencia WiFi/Bluetooth, actualizaciones, deriva
  del ratón, logs.
- [Contribuir](CONTRIBUTING.md) (en inglés): entorno de desarrollo, pruebas en el dispositivo, versiones.
- [Seguridad](SECURITY.md) (en inglés): modelo de emparejamiento, privilegios, actualizaciones y cómo
  informar de fallos.
- [Historial de cambios](CHANGELOG.md) (en inglés).

## Cómo funciona

- `airkeys/app.py`: la app de pantalla. Captura el teclado del Cardputer, dibuja en el LCD, lee el IMU
  y envía informes HID al servicio por `/run/airkeys-zero/hid.sock` (solo grupo `input`).
- `airkeys/daemon.py`: servicio de systemd (usuario sin privilegios `airkeys-zero`). Registra el
  registro SDP de HID y un agente de emparejamiento en BlueZ (el agente solo mientras el modo
  emparejamiento está activo), gestiona los canales L2CAP de HID y recuerda los PC emparejados y el
  sistema de cada uno.
- `airkeys/keymap.py`: códigos de tecla del CardputerZero → códigos HID, incluida la capa Sym, la
  traducción a distribución española/US y lo poco que Linux escribe distinto. `airkeys/hidp.py`:
  descriptor HID, registro SDP y protocolo HIDP. `airkeys/motion.py`: algoritmos de ratón aéreo e
  inclinación.
- `airkeys/btsetup.py` + `airkeys-zero-bluetooth`: el ajuste de Bluetooth. La app lee la línea de
  órdenes de `bluetoothd` para saber si hace falta y, solo cuando se lo pides, ejecuta el ayudante con
  sudo para aplicarlo o deshacerlo.
- `airkeys/btcoex.py` + `airkeys-zero-coex.service`: la coexistencia WiFi/Bluetooth. El servicio (sin
  root, solo con `CAP_NET_ADMIN` y sin red IP) lee y cambia los tres valores de coexistencia del chip
  con la orden de fabricante del driver WiFi por netlink (lo mismo que envía `iw dev wlan0 vendor`) y
  deja su informe en `/run/airkeys-zero-coex/status.json`. La app y `airkeysd` solo leen ese informe;
  `airkeys-zero-bluetooth coex-off` / `coex-on` la quitan y la activan como root.
- `airkeys/store.py` + `airkeys/updater.py`: la búsqueda de actualizaciones. La app de pantalla
  (nunca el servicio) lee la lista pública de apps de la Store por HTTPS. `airkeys/update_root.py` +
  `airkeys-zero-update`: el ayudante de root que la app ejecuta con sudo para actualizar; descarga,
  comprueba e instala el paquete por su cuenta.

## Compilar

```sh
python3 -m unittest discover -s tests     # tests (en cualquier sistema)
bash scripts/build-deb.sh                 # dist/airkeys-zero_<versión>_all.deb (necesita dpkg-deb)
```

Desde Windows, `scripts/deploy.ps1` copia el código al Cardputer, construye el paquete allí y lo
instala. GitHub Actions construye el `.deb` en cada push.

## Licencia

MIT. Ver [LICENSE](LICENSE).
