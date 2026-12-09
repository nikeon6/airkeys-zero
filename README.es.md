<p align="center"><img src="assets/icon-256.png" width="128" alt="Icono de AirKeys Zero"></p>

<h1 align="center">AirKeys Zero</h1>

<p align="center">Convierte el <a href="https://docs.m5stack.com/en/CardputerZero">M5Stack CardputerZero</a> en un
<b>teclado Bluetooth, mando multimedia y ratón aéreo</b> inalámbrico para Windows, Linux y Android (macOS aún no),
con <b>dictado por voz sin internet</b>.</p>

<p align="center"><a href="README.md">Read in English</a></p>

<p align="center">
  <img src="screenshot/es/keyboard.png" width="320" alt="Modo teclado">
  <img src="screenshot/es/mouse.png" width="320" alt="Modo ratón">
  <img src="screenshot/es/voice.png" width="320" alt="Dictado por voz">
</p>

---

## Funciones

- Teclado, ratón y teclas multimedia por **Bluetooth Classic HID**. Los PC con Windows y Linux y los
  móviles Android lo emparejan como cualquier teclado Bluetooth: no hace falta instalar nada en ellos.
- **Sin nada que ajustar**: la instalas, la abres y emparejas, en la imagen oficial y en
  [Gh0st OS](#gh0st-os).
- **Todas las teclas del CardputerZero**: letras, números, los símbolos de la capa Sym, la capa Fn
  (F1-F12, flechas, Inicio/Fin, RePág/AvPág, Insert/Supr, Impr Pant) y las teclas multimedia
  (reproducir/pausa, anterior/siguiente, volumen, silencio, brillo).
- **Respeta la distribución de teclado del PC**: los símbolos de la capa Sym salen bien tanto si el
  PC usa la distribución **Español** como **Inglés (EE. UU.)** (se elige en Menú > Teclado del PC),
  con Windows, Linux o Android. Al emparejar cada dispositivo dices qué sistema usa y AirKeys lo
  recuerda (Menú > General > **Sistema del PC**).
- **Modo ratón** con varias formas de apuntar:
  - **Ratón aéreo** con el giroscopio BMI270: gira el Cardputer a los lados y levanta o baja el borde
    de arriba.
  - **Joystick por inclinación** con el acelerómetro, o simplemente con las **flechas** (con aceleración).
- **Dictado por voz sin internet** (opcional, desactivado hasta que lo activas): pulsa
  **Ctrl+Alt+V**, habla en español o en inglés y AirKeys lo escribe en el PC, con la puntuación que
  dictes. La voz se reconoce en el propio CardputerZero, con el motor de voz que elijas (*Preciso* o
  *Ligero*); tu voz nunca sale de él ([detalles](#dictado-por-voz)).
- Se reconecta al último PC en cuanto pulsas una tecla, como un teclado Bluetooth de verdad (si lo
  desconectaste tú, solo al pulsar Enter).
- Recuerda varios dispositivos: Menú > Dispositivos muestra cuál está conectado, y con Enter sobre
  otro cambias a él ([detalles](#cambiar-de-dispositivo)).
- Si el chip Bluetooth del CardputerZero deja de responder, AirKeys se da cuenta en segundos mientras
  escribes (en un minuto como mucho si la conexión está sin uso), también con un PC conectado, y lo
  reinicia ella sola, como mucho dos veces por hora, o te lo ofrece ([Solución de problemas](docs/TROUBLESHOOTING.es.md#airkeys-deja-de-escribir-o-no-conecta-el-chip-bluetooth-no-responde)).
- **Coexistencia WiFi/Bluetooth, activada de serie**: el WiFi y el Bluetooth del CardputerZero
  comparten una sola radio, y AirKeys hace que se turnen, así que el Bluetooth va mucho más estable
  con el WiFi encendido ([detalles](#coexistencia-wifibluetooth)). Se puede quitar en Menú >
  Dispositivos.
- Muestra el estado de la conexión, el Bloq Mayús del PC y la batería.
- Interfaz en **español e inglés** (según el idioma del sistema; se cambia en Menú > General).
- Ahorra batería: la pantalla se apaga tras el tiempo de inactividad del launcher (30 s por defecto) y
  cualquier tecla la enciende; el teclado y el ratón siguen funcionando con la pantalla apagada.
- Te avisa cuando la Store tiene una versión nueva y la instala por ti, si quieres
  (mira [Actualizaciones y privacidad](#actualizaciones-y-privacidad)).

> **Extra:** una vez emparejado, el PC o el móvil también puede sonar por el CardputerZero, como por un
> **altavoz** Bluetooth. Es el audio Bluetooth (A2DP) del propio CardputerZero, no de AirKeys. Si el
> sonido se va a él y no lo quieres, vuelve a elegir tu salida habitual (en Windows, en el icono del
> altavoz de la barra de tareas; en Linux, en la configuración de sonido; en [Android](#android), en
> los ajustes del dispositivo). Ese sonido comparte el chip de radio del
> CardputerZero con AirKeys y con el WiFi. Con la [coexistencia WiFi/Bluetooth](#coexistencia-wifibluetooth)
> quitada, el sonido del PC por el CardputerZero bloqueó el chip Bluetooth en pocos minutos en
> nuestras pruebas; con ella activada (como viene de serie), no.

## Instalación

En el CardputerZero (imagen oficial, Debian 13 + APPLaunch, o [Gh0st OS](#gh0st-os)), desde la Store o
con el paquete:

```sh
sudo apt install ./airkeys-zero_0.3.1_arm64.deb
```

Después abre **AirKeys Zero** y [empareja](#emparejar-con-un-pc-o-un-móvil). No hay que ajustar nada antes.

Desde la 0.3.0, el paquete está hecho para el procesador del CardputerZero (`arm64`; antes era
`all`), porque incluye las bibliotecas nativas de reconocimiento de voz: descarga unos 11 MB y ocupa
38 MB instalado. Los modelos de voz no van dentro: cada uno se descarga solo cuando lo pides.
Actualizar desde la 0.2.x en el propio menú de AirKeys funciona como siempre.

Al instalarla o actualizarla también se activa la [coexistencia WiFi/Bluetooth](#coexistencia-wifibluetooth)
en el chip de radio del CardputerZero; AirKeys te lo cuenta una vez, en una pantalla, la primera vez
que la abres con la coexistencia ya aplicada.

¿Vienes de la 0.1.1? Actualízala desde la app Store (**Installed → AirKeys Zero**, Enter y después
**7**): la 0.1.1 no puede actualizarse sola. Las versiones siguientes también se pueden instalar
desde el propio menú de AirKeys.

### Bluetooth: no hay nada que ajustar

Tu PC abre los canales de teclado (HID) del Bluetooth clásico, y el plugin `input` de `bluetoothd`
(la parte que deja conectar teclados y ratones **al** CardputerZero) también los escucha. El PC
llega a quien los abrió primero, así que el servicio de AirKeys arranca justo antes que
`bluetoothd`. Al instalar AirKeys, el Bluetooth se reinicia una vez para eso (sus conexiones se
cortan un momento).

Los teclados, ratones y mandos Bluetooth *clásicos* del propio CardputerZero también llegan entonces
a AirKeys cuando se reconectan. AirKeys le pide a `bluetoothd` que los conecte él, y eso funciona con
los que aceptan una llamada. Uno que solo se conecta por sí mismo puede dejar de conectarse; si el
tuyo no vuelve, mira [Solución de problemas](docs/TROUBLESHOOTING.es.md#mi-teclado-o-mando-bluetooth-ya-no-se-conecta-al-cardputerzero).
Los BLE y el audio Bluetooth no cambian.

Si hiciste el **ajuste de Bluetooth** que necesitaban las versiones anteriores, para ti no cambia nada.
Puedes deshacerlo: AirKeys funciona sin él.

En dos casos la app todavía dice *Falta el ajuste de Bluetooth* y ofrece ese ajuste: hay un teclado,
ratón o mando de esos emparejado con el CardputerZero y aún ningún PC con AirKeys (así decides tú);
o el servicio de AirKeys no pudo arrancar antes que `bluetoothd` (entonces normalmente basta con
reiniciar el CardputerZero). Si pulsas Enter, AirKeys lo aplica mediante sudo, una sola vez (en
Gh0st OS muestra el comando para escribirlo tú):

- Contraseña: en un CardputerZero de serie, el asistente de configuración de la imagen deja que tu
  usuario use sudo sin contraseña, así que AirKeys no te pide nada. Si tu usuario necesita
  contraseña para sudo, AirKeys te pide la de tu usuario del CardputerZero.
- Qué cambia: `bluetoothd` arranca con `--noplugin=input` (un ajuste de systemd,
  `/etc/systemd/system/bluetooth.service.d/airkeys-zero.conf`). Mientras esté aplicado, los
  teclados, ratones y mandos Bluetooth *clásicos* no pueden conectarse al CardputerZero; los BLE sí,
  y el audio Bluetooth no cambia.
- Para deshacerlo: en el menú de AirKeys (Menú > Dispositivos > **Ajuste de Bluetooth**), con
  `sudo airkeys-zero-bluetooth disable` o desinstalando AirKeys Zero.
- Para aplicarlo a mano (por ejemplo por SSH): `sudo airkeys-zero-bluetooth enable`. También activa y
  arranca el servicio de AirKeys si no está en marcha.

### Gh0st OS

AirKeys funciona en Gh0st OS (probada con la 0.6.0) como en la imagen oficial, también el dictado por
voz, sin escribir nada en un terminal. Si el Bluetooth está apagado, enciéndelo antes en la app
**Settings** del sistema. Lo que cambia allí:

- **Actualizaciones**: en Gh0st OS las apps nunca tienen permisos de administrador, así que AirKeys no
  puede instalar sus propias actualizaciones. Actualízala desde la app Store: el menú dice **AirKeys X
  está en la Store**.
- Quitar o activar la [coexistencia WiFi/Bluetooth](#coexistencia-wifibluetooth) muestra el comando que
  hay que escribir en la app Terminal. Si el chip Bluetooth deja de responder, AirKeys te pide que
  reinicies el CardputerZero.
- El dictado no pausa ni el escritorio ni otras apps, así que el menú del dictado no tiene esas dos
  filas.
- **Pantalla**: con AirKeys delante, Gh0st OS no oscurece ni bloquea el dispositivo por su cuenta.
  AirKeys apaga su propia pantalla y sigue funcionando, como en la imagen oficial.

## Emparejar con un PC o un móvil

1. Abre AirKeys Zero. Pulsa
   **Ctrl+Alt+Esc** → **Emparejar un PC nuevo** → Enter (la primera vez el menú se abre solo).
2. Elige el sistema que usa el PC o móvil nuevo, **Windows**, **Linux** o **Android** (↑↓ y Enter).
   La primera vez AirKeys pregunta también qué teclado tiene (mira [Distribuciones de
   teclado](#distribuciones-de-teclado)). Después muestra los pasos para ese sistema y queda visible
   durante 3 minutos. Si te equivocas, se corrige luego en Menú > General > **Sistema del PC** y en
   Menú > **Teclado del PC**.
3. En el PC o el móvil, añade un dispositivo Bluetooth como se explica abajo y elige **AirKeys Zero**.
   Si ya sale en su lista de antes, quítalo allí primero.
4. La pantalla sigue al PC ella sola: *Emparejado con &lt;tu PC&gt;* y *Abriendo el teclado…*, y
   después la pantalla principal, con *Conectado a &lt;tu PC&gt;* y, en modo teclado, el sistema del
   PC. Si algo lo impide, la pantalla dice qué es: el PC
   [tiene un emparejamiento antiguo de AirKeys Zero](docs/TROUBLESHOOTING.es.md#el-pc-tiene-un-emparejamiento-antiguo-de-airkeys-zero),
   se emparejó pero
   [no abrió el teclado](docs/TROUBLESHOOTING.es.md#se-emparejó-pero-no-abrió-el-teclado), o el
   [Bluetooth del CardputerZero está apagado](docs/TROUBLESHOOTING.es.md#airkeys-dice-bluetooth-apagado-ve-a-settings).
5. Comprueba que la **Distribución del PC** de AirKeys (Menú > Teclado del PC) coincide con la del PC o
   móvil: mira [Distribuciones de teclado](#distribuciones-de-teclado).

El dispositivo nuevo es el que AirKeys usa desde entonces. Los demás siguen en
[Menú > Dispositivos](#cambiar-de-dispositivo).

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

### Android

**Ajustes → Dispositivos conectados → Emparejar nuevo dispositivo** y después **AirKeys Zero** →
**Emparejar**. Los nombres cambian un poco según la marca. Funcionan el teclado, el puntero, las teclas
multimedia y el dictado.

- **Distribución**: usa la misma en los dos lados, o los símbolos saldrán mal. Con AirKeys conectada,
  busca en los ajustes del móvil **Teclado físico** (suele estar en **Sistema → Teclado**, o en
  **Sistema → Idiomas e introducción de texto**), elige allí *Español* o *Inglés (EE. UU.)*, y lo mismo
  en AirKeys (Menú > Teclado del PC).
- Con *Español*, `~`, `^` y el acento grave suelto salen como los parecidos `˜`, `ˆ` y `ˋ`: ninguna
  tecla de la distribución española de Android escribe los normales. Si los necesitas (contraseñas,
  código), usa *Inglés (EE. UU.)* en los dos lados.
- **Sonido**: el móvil puede sonar por el CardputerZero. Si no lo quieres, abre los ajustes de AirKeys
  Zero en la lista de Bluetooth del móvil y quita **Audio multimedia** (y **Llamadas**, si sale).

iPhone y iPad no se han probado.

### Cambiar de dispositivo

<img src="screenshot/es/devices.png" width="320" alt="La página Dispositivos">

AirKeys recuerda todos los dispositivos que emparejas y escribe en uno cada vez. **Ctrl+Alt+Esc** →
**Dispositivos** → Enter muestra la lista, con *Conectado* junto al que lo está:

- **Enter** sobre otro cambia a él: AirKeys suelta el actual y la pantalla principal dice
  *Conectando con …*. Si no funciona, un mensaje dice por qué ([qué significa cada
  uno](docs/TROUBLESHOOTING.es.md#cambiar-a-otro-dispositivo)).
- **Enter** sobre el conectado lo desconecta. Después ninguna tecla lo vuelve a llamar sin querer: la
  pantalla principal dice *Desconectado*, **Enter** lo conecta y **Esc** abre el menú.
- **→** (la flecha al final de la fila) abre la página propia de un dispositivo: conectarlo o
  desconectarlo, u **Olvidar este dispositivo**.

### Arranque dual (Windows y Linux en el mismo PC)

Los dos sistemas usan la misma dirección Bluetooth del PC, pero cada uno guarda su propio
emparejamiento, así que AirKeys solo puede estar emparejado con uno de ellos a la vez. Para cambiar:
con el sistema actual conectado, abre Menú > Dispositivos en AirKeys, pulsa → sobre ese PC y elige
**Olvidar este dispositivo** (ese sistema también borra el emparejamiento), arranca el otro sistema
y vuelve a emparejar con **Emparejar un PC nuevo**, eligiendo su sistema. Repítelo cada vez que
cambies.

## Distribuciones de teclado

En AirKeys, pon Menú > Teclado del PC > **Distribución del PC** en la distribución con la que
escribe el PC: **Español (España)** o **Inglés (EE. UU.)**. Es un único ajuste para todos tus PC y móviles.
Las letras y los números funcionan con cualquier distribución; solo dependen de ella los símbolos de
la capa Sym. Hasta que cambias algún ajuste sigue el idioma del propio CardputerZero, y AirKeys la
pregunta una vez, la primera vez que emparejas un PC: en un sistema sin idioma puesto sería siempre
Inglés (EE. UU.). Para un móvil, mira también [Android](#android).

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
Windows lo hace por su cuenta, y en Linux y Android lo hace AirKeys para estas teclas.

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
| Modo teclado o ratón | **Ctrl+Alt+V** | Solo con el [dictado por voz](#dictado-por-voz) activado: pulsa para empezar a dictar, y otra vez para terminar |
| Modo ratón | Mover el Cardputer | Ratón aéreo / inclinación (si está activado en Menú > Ratón) |
| Modo ratón | Flechas (Fn+F/Z/X/C) o **F Z X C** sin Fn | Mover el puntero (con Mayús, movimiento fino) |
| Modo ratón | **Espacio** / **Enter** | Botón izquierdo (mantener para arrastrar) |
| Modo ratón | **V** / **B** | Botón derecho / central |
| Modo ratón | **E** / **D** | Rueda arriba / abajo |
| Modo ratón | **R** | Recentrar / recalibrar el sensor |
| Modo ratón | **Esc** | Volver al modo teclado |
| Menú | ↑↓ (Fn+F/X o F/X) · Enter · ←→ · Esc | Elegir · hacer lo que dice la fila, o abrir un grupo (›; también con →) · cambiar un valor (‹ ›) · volver |
| Menú | Mantener **Esc** 3 s, o **Ctrl+Alt+Q** | Salir de AirKeys Zero (en el menú principal y sus páginas, también la de Dictado por voz) |

### Menú

**Ctrl+Alt+Esc** lo abre sobre **Emparejar un PC nuevo**, así que Ctrl+Alt+Esc y Enter siempre
empareja. Los ajustes están en grupos, cada uno en su página, y todas las filas siguen una sola
regla:

- **›** al final: → abre su página. En el menú principal también la abre Enter; sobre un dispositivo
  (Menú > Dispositivos), Enter lo conecta o lo desconecta. La cabecera de una página dice dónde
  estás, por ejemplo *Menú › Ratón*.
- **‹ valor ›**: se cambia con ← y → (también con Enter).
- Sin marca: Enter hace lo que dice la fila, o la línea de abajo.

**Esc** vuelve atrás: desde una página, al menú principal, sobre la fila de esa página (desde la
página de un dispositivo, donde ← hace lo mismo, a la lista de dispositivos); desde el menú
principal, lo cierra. Cada página se abre siempre en la misma fila (la primera; en la de
Dictado por voz, **Dictado**), así que las teclas para llegar a una fila son siempre las mismas: por
ejemplo, **Ctrl+Alt+Esc, ↓, Enter, Enter** desconecta el PC (o, si no hay ninguno conectado, vuelve
a llamar al último). Mantener **Esc** 3 s, o **Ctrl+Alt+Q**, sale de AirKeys desde el menú
principal o cualquiera de sus páginas, también la de Dictado por voz (no desde una pantalla que abre
una fila, como la de emparejar: ahí Esc vuelve atrás). Si una lista tiene más filas de las que
caben, una barrita fina a la derecha lo indica.

| Menú principal | Qué hace |
| --- | --- |
| **Actualizar a X** | Solo si hay una versión nueva de AirKeys: la instala ([Actualizaciones y privacidad](#actualizaciones-y-privacidad)). No sale en Gh0st OS |
| **AirKeys X está en la Store** | Solo si la Store tiene una AirKeys más reciente que solo puede instalar la app Store: actualízala allí |
| **Reiniciar chip Bluetooth** | Solo si el chip Bluetooth no responde y AirKeys no ha podido reiniciarlo sola |
| **Emparejar un PC nuevo** | Elegir Windows, Linux o Android (y, la primera vez, su teclado) y emparejar un PC o un móvil |
| **Dispositivos ›** | Abre la página Dispositivos. La línea de abajo dice qué dispositivo está conectado (en verde) o a cuál se está llamando (en amarillo) y, antes que nada, si algo impide que el Bluetooth funcione |
| **Ratón ›** | Abre la página Ratón: cómo apunta el modo ratón |
| **Teclado del PC ›** | Abre la página Teclado del PC: la distribución con la que escriben tus PC |
| **Dictado por voz ›** | Abre su propia página ([El menú del dictado](#el-menú-del-dictado)), o la descarga del modelo si el motor de voz elegido aún no tiene modelo para ese idioma ([Dictado por voz](#dictado-por-voz)) |
| **General ›** | Abre la página General: idioma, sistema del PC, actualizaciones y versión instalada |
| **Salir de AirKeys** | Cerrar AirKeys Zero (**Ctrl+Alt+Q**, o mantener Esc 3 s en el menú principal o en una de sus páginas, hace lo mismo) |

Las tres primeras filas son avisos: solo salen, arriba, cuando hay algo que hacer.

| Dispositivos | Qué hace |
| --- | --- |
| Una fila por dispositivo, con su nombre | El conectado (*Conectado*, o *Conectando…* mientras se le llama) o, si no hay, el último va primero. **Enter** conecta con él y suelta el actual; sobre el conectado (o al que se está llamando), Enter lo desconecta. **→** abre su página: **Conectar** o **Desconectar**, y **Olvidar este dispositivo**, que borra su emparejamiento (si está conectado, borra también el suyo; si no, quita AirKeys Zero en sus ajustes de Bluetooth) |
| **Ninguno todavía: empareja uno** | Solo si no hay ningún dispositivo: lo mismo que **Emparejar un PC nuevo** |
| **Ajuste de Bluetooth** | Aplicar o deshacer el ajuste de Bluetooth. Solo sale donde hace falta o donde ya se hizo |
| **Coexistencia WiFi/BT** | Solo con el WiFi integrado del CardputerZero: *Sí* (de serie), *No* o *Pendiente* (aún no se aplica). Enter la quita (pregunta antes) o la vuelve a activar ([Coexistencia WiFi/Bluetooth](#coexistencia-wifibluetooth)) |

| Ratón | Qué hace |
| --- | --- |
| **Ratón por movimiento** | Cómo apunta el modo ratón: Aire (giroscopio), Inclinar o No (solo teclas) |
| **Sensibilidad** | Velocidad del puntero, de 1 a 10 |
| **Invertir ejes** | No, X, Y o X+Y |

| Teclado del PC | Qué hace |
| --- | --- |
| **Distribución del PC** | Español (España) o Inglés (EE. UU.): la distribución con la que escriben tus PC (un ajuste para todos) |

| General | Qué hace |
| --- | --- |
| **Idioma** | Español o inglés |
| **Sistema del PC** | Windows, Linux o Android, para el PC conectado (o, si no hay, el último); cada PC guarda el suyo. Solo cambia cómo se escriben algunos símbolos |
| **Buscar actualizaciones** | Enter busca ahora; ←→ pone la búsqueda automática en *Auto* o *No* |
| **Versión** | La versión instalada. Enter busca una más nueva |

## Dictado por voz

Habla al CardputerZero y AirKeys escribe en el PC lo que dices, en **español** o en **inglés**. La
voz se reconoce en el propio CardputerZero, sin internet, con uno de dos motores de voz:
[Moonshine Voice](https://github.com/moonshine-ai/moonshine) (*Preciso*, el de serie) o
[Vosk](https://github.com/alphacep/vosk-api) (*Ligero*). Tu voz nunca sale del dispositivo. Viene
**desactivado** hasta que lo activas.

### Activarlo

1. Pulsa **Ctrl+Alt+Esc**, selecciona **Dictado por voz**, pulsa Enter y, sobre **Dictado**, pulsa
   ← o → para elegir **Español** o **Inglés**. Es el idioma en el que vas a hablar, y puede ser
   distinto del de la pantalla.
2. La primera vez, AirKeys necesita el modelo de voz de ese idioma para el motor elegido (*Preciso*,
   salvo que cambies **Motor de voz** en el menú del dictado). La línea de abajo dice entonces
   *Enter: descargar el modelo (27 MB)*. Pulsa Enter ahí mismo, o sobre **Descargar el modelo de
   voz**, arriba en la página: una pantalla explica qué hace el dictado, qué modelo hace falta y su tamaño
   (*Modelo español (Preciso): 27 MB, una vez.*) y de dónde viene
   (*Desde GitHub (AirKeys Zero) · MIT.*, o *Apache-2.0* para los modelos del motor *Ligero*).
   **Enter** lo descarga; **Esc** lo deja para otro momento y abre el menú del dictado en
   **Motor de voz**, para elegir el otro motor (puede que su modelo ya esté). No se descarga nada
   antes de pulsar Enter.
3. La pantalla de descarga muestra cuánto lleva y después comprueba e instala el modelo. Esc la
   cancela. La primera vez sale a continuación *Cómo dictar*, y después *Modelo listo · Ctrl+Alt+V
   para dictar*.

| Motor | Idioma | Modelo | Descarga | En la tarjeta SD | Espacio libre para instalarlo | Memoria libre que necesita |
| --- | --- | --- | --- | --- | --- | --- |
| *Preciso* | Español | `moonshine-tiny-streaming-es-26_08_24` | 27 MB | 31 MB | 71 MB | unos 140 MB |
| *Preciso* | Inglés | `moonshine-tiny-streaming-en-26_11_02` | 39 MB | 44 MB | 96 MB | unos 175 MB |
| *Ligero* | Español | `vosk-model-small-es-0.42` | 40 MB | 58 MB | 110 MB | unos 125 MB |
| *Ligero* | Inglés | `vosk-model-small-en-us-0.15` | 41 MB | 68 MB | 122 MB | unos 150 MB |

Cada modelo se descarga una sola vez y después funciona sin internet (mira
[Privacidad del dictado](#privacidad-del-dictado)). Cada motor tiene su propio modelo para cada
idioma: cambiar de motor no descarga nada por sí solo ni borra nada. Si vuelves a poner Menú >
Dictado por voz > **Dictado** en *No*, se detiene cualquier dictado y el modelo sale de la memoria:
AirKeys deja de usar el micrófono y Ctrl+Alt+V vuelve a llegar al PC. Los modelos descargados se
quedan hasta que los borras desde el menú del dictado.

### El motor de voz: Preciso o Ligero

**Motor de voz**, en el menú del dictado, elige qué reconoce tu voz. La línea de debajo lo resume:
*Acierta más, pero usa todo el procesador* o *Más ligero y rápido, pero se equivoca más*.

| | *Preciso* (el de serie) | *Ligero* |
| --- | --- | --- |
| Motor de voz | Moonshine Voice, modelos *tiny streaming* (MIT) | Vosk, modelos pequeños (Apache-2.0) |
| Palabras acertadas, en nuestra prueba en español | un 95 % | entre el 85 y el 90 % |
| Procesador mientras dictas | los cuatro núcleos | más o menos medio núcleo |
| Memoria libre que necesita (español / inglés) | unos 140 / 175 MB | unos 125 / 150 MB |
| Carga del modelo | de 3,5 a 7 segundos | de 7 a 10 segundos |
| Texto tras terminar una frase, en nuestras pruebas | unos 2 segundos (como mucho unos 4) | unos 1,3 segundos (hasta 5 cuando junta dos frases) |

- **Preciso** se equivoca mucho menos, acierta más a menudo con las tildes y los nombres, y no junta
  tus frases. Necesita todo el procesador mientras hablas, y va muy justo para seguir tu voz: el
  proceso de voz tiene menos prioridad, así que el teclado, el ratón y la pantalla van primero,
  pero si otros programas mantienen ocupado el procesador, el reconocimiento se retrasa (mira
  [Cuando el reconocimiento se retrasa](#cuando-el-reconocimiento-se-retrasa)).
- **Ligero** deja libre casi todo el procesador y necesita algo menos de memoria, pero se equivoca
  más, a veces se come una tilde, y junta dos frases en una cuando haces una pausa corta entre ellas.

Empieza con *Preciso*. Elige *Ligero* cuando el dictado se pare con *Iba con retraso: prueba el
motor Ligero*, cuando otros programas del CardputerZero necesiten el procesador mientras dictas,
o cuando no haya memoria suficiente para *Preciso* (por ejemplo, con una pantalla HDMI conectada,
cuando el escritorio no se pausa).

Al cambiar de motor, un modelo cargado sale de la memoria al momento (un escritorio en pausa sigue
en pausa). El siguiente Ctrl+Alt+V carga el modelo del otro motor y, si aún no está, ofrece
descargarlo.

### Dictar

Con un PC conectado, en modo teclado o ratón:

- **Pulsa Ctrl+Alt+V** para empezar, habla y vuelve a pulsarlo para terminar. Cada frase se escribe
  cuando haces una pausa. Da igual cuánto tiempo mantengas las teclas.
- O elige **Dictar ahora** en el menú del dictado.

Si el PC está emparejado pero no conectado, AirKeys lo llama primero (*Conectando con …*); el
micrófono solo se abre cuando ya está conectado.

El primer dictado después de abrir AirKeys, o después de que el modelo haya salido solo de la memoria
(5 minutos después del último dictado), carga el modelo: unos segundos (de 3,5 a 7 con *Preciso* y
de 7 a 10 con *Ligero*, en nuestras pruebas). La línea de estado dice *Escuchando · cargando… 6 s*:
el micrófono ya está abierto, así que puedes empezar a hablar; se escribe en cuanto el modelo está
listo. Así pueden esperar unos 30 segundos de voz; si la carga tarda más, la pantalla dice *Lo que
dijiste al cargar se perdió*. Con *Preciso*, que va muy justo para seguir tu voz, ese texto llega
tarde al principio y se pone al día poco a poco: si quieres cada frase al momento, espera a ver
*Escuchando en …* antes de hablar.

La pantalla mientras dictas:

- **El micrófono de la cabecera**: rojo mientras el micrófono está abierto, azul mientras el modelo
  está cargado (listo, con el micrófono cerrado) y gris si el dictado está activado pero el modelo no
  está cargado.
- **La línea de estado**: *Escuchando en español*, con un medidor de nivel que se mueve con tu voz
  (después del [nivel automático](#nivel-del-micrófono)); *Terminando la frase…* y *Escribiendo en
  el PC…*; *Conectando con …*; *Pausando el escritorio…*.
- **El texto**: la última frase escrita, en blanco, y lo que se está oyendo, en gris (con *Preciso*
  cambia más o menos una vez por segundo). Solo se escriben las frases terminadas, nunca las palabras
  en gris.
- **La línea de debajo** muestra avisos y cuentas atrás, y la de abajo del todo, las teclas.

AirKeys escribe a través del teclado Bluetooth, como pulsaciones de teclas en la **Distribución del
PC** que elegiste (Menú > Teclado del PC), a unos 35-40 caracteres por segundo.

| Teclas mientras dictas | Acción |
| --- | --- |
| **Ctrl+Alt+V** | Terminar: se escribe la última frase y el dictado acaba |
| **Esc** | Descartar la frase sin terminar (o parar lo que se está escribiendo) y salir |
| **Ctrl+Alt+Esc** / **Ctrl+Alt+M** | Terminar y después abrir el menú / cambiar entre modo teclado y ratón |
| **Ctrl+Alt+Q** | Descartar y salir de AirKeys Zero |
| Cualquier otra tecla | Va al PC como siempre. Mientras se termina o se escribe una frase, espera y va justo después, en orden. Una tecla que no sea Mayús, Ctrl ni Alt pulsada mientras hay palabras en gris termina antes esa frase: dila y pulsa Enter, y el Enter llega después del texto |

Si empiezas a dictar desde el modo ratón, el puntero se queda quieto (mientras tanto las teclas son
de teclado) y al terminar vuelves al modo ratón. Con el dictado activado, Ctrl+Alt+V ya no llega al
PC (por ejemplo, el Pegado especial de Office); pon Menú > Dictado por voz > **Dictado** en *No*
cuando lo necesites allí.

El dictado termina solo:

- tras 15 segundos sin palabras nuevas (los 5 últimos se cuentan en pantalla): *Dictado parado: no
  se oía nada*;
- tras 3 minutos en cualquier caso (los 10 últimos segundos se cuentan): vuelve a empezar para
  seguir;
- cuando falta memoria, o al conectar una pantalla HDMI con el escritorio en pausa (mira
  [más abajo](#memoria-y-el-escritorio-hdmi));
- cuando el reconocimiento se queda muy atrás de tu voz, unos 24 segundos (mira
  [más abajo](#cuando-el-reconocimiento-se-retrasa)).

Si el PC se desconecta (o se conecta otro PC) mientras dictas, el micrófono se cierra y la pantalla
dice *En pausa: PC desconectado*. Lo que no llegó al PC se queda en pantalla como *Sin escribir: «…»*:
**Enter** vuelve a conectar, lo escribe (si no han pasado 60 segundos) y vuelve a escuchar; **Esc**
sale. *Se cortó: revisa el PC* significa que una frase se quedó a medias: mira qué llegó.

**Qué se escribe:**

- Los espacios y las mayúsculas se ponen solos, según lo último que escribió AirKeys: mayúscula al
  empezar, después de `.` `?` `!` y después de una línea nueva; un espacio entre palabras y entre
  frases, pero no después de una línea nueva ni de un signo de apertura. AirKeys no ve lo que ya hay
  en el PC: si haces clic en otro sitio, puede que tengas que corregir la mayúscula o el espacio de
  la primera frase.
- Al hacer una pausa no se pone punto: dilo.
- En español se añaden `¿` y `¡` cuando toda la pregunta o la exclamación cabe en una frase
  (*hola coma qué tal interrogación* → `Hola, ¿qué tal?`). En inglés, *i* pasa a `I`.
- Los números salen en letra (*veintitrés*, *twenty three*).
- *Preciso* escribe su propia puntuación y sus mayúsculas. AirKeys le quita los `.` `,` `;` `:` `!`
  `?` `¿` `¡` `…` (salvo entre dos cifras, como en `9:30`) y la mayúscula que pone al principio de
  cada frase, para que solo puntúen tus órdenes habladas y las mayúsculas sigan las reglas de
  arriba. Las mayúsculas dentro de una frase, como en los nombres (*Íñigo*), se quedan.
- *Cardputer*, *AirKeys* y *M5Stack* se corrigen cuando el reconocedor los escribe mal (mira
  [Nombres de productos](#nombres-de-productos)).
- Con *Ligero*, una frase de una sola palabra de la que el reconocedor no está seguro (suele ser un
  clic o un ruido) no se escribe. *Preciso* no dice cuán seguro está de cada palabra, así que con él
  una palabra sola siempre se escribe.
- Con la **Distribución del PC** en *Español (España)*, las tildes, la `ñ`, la `ü`, `¿` y `¡` se
  escriben con las teclas de esa distribución. *Inglés (EE. UU.)* no tiene tildes: el dictado en
  español escribe `a` por `á` y `n` por `ñ` y se salta `¿` `¡`, y la pantalla lo avisa. La
  distribución de español de Latinoamérica no está soportada. Se tiene en cuenta el Bloq Mayús del
  PC.
- En nuestras pruebas (una sola persona, 135 palabras en español), *Preciso* acertó un 95 % de las
  palabras y *Ligero* entre el 85 y el 90 %. Los fallos típicos son las palabras cortas y los
  nombres; *borra eso* borra una frase que ha salido mal.

### Órdenes habladas

Vienen activadas (**Órdenes habladas** en el menú del dictado las quita, y entonces cada palabra se
escribe tal cual). Siguen el idioma del dictado, no el de la pantalla.

Puntuación y líneas nuevas, en cualquier punto de una frase:

| Escribe | Español | Inglés |
| --- | --- | --- |
| `.` | *punto*, *punto y seguido*, *punto final* | *period*, *full stop* |
| `,` | *coma* | *comma* |
| `;` | *punto y coma* | *semicolon* |
| `:` | *dos puntos* | *colon* |
| `...` | *puntos suspensivos* | *ellipsis*, *dot dot dot* |
| `¿` | *abre interrogación*, *abrir interrogación* | |
| `?` | *cierra interrogación*, *cerrar interrogación*, *signo de interrogación*, *interrogación* | *question mark* |
| `¡` | *abre exclamación*, *abrir exclamación*, *abre admiración*, *abrir admiración* | |
| `!` | *cierra exclamación*, *cerrar exclamación*, *cierra admiración*, *cerrar admiración*, *signo de exclamación*, *signo de admiración*, *exclamación* | *exclamation mark*, *exclamation point* |
| `(` | *abre paréntesis*, *abrir paréntesis* | *open parenthesis* |
| `)` | *cierra paréntesis*, *cerrar paréntesis* | *close parenthesis* |
| `"` | *abre comillas*, *abrir comillas*, *cierra comillas*, *cerrar comillas* | *open quote*, *close quote*, *unquote* |
| `-` (sin espacios) | *guion*, *guión* | *hyphen*, *dash* |
| **Enter** | *nueva línea*, *salto de línea* | *new line* |
| **Enter** dos veces | *nuevo párrafo* | *new paragraph* |
| `.` y **Enter** | *punto y aparte* | |

> **Cuidado: *nueva línea* pulsa Enter.** En las apps de chat y en muchos cuadros de mensaje eso
> envía el mensaje, y en un terminal ejecuta la orden. Por eso estas órdenes solo cuentan al **final**
> de una frase: dilas lo último y haz una pausa. En mitad de una frase se escriben como palabras.

Órdenes de edición, solo cuando son la frase entera (con una pausa antes y otra después):

| Español | Inglés | Qué hace |
| --- | --- | --- |
| *borra eso*, *borrar eso* | *scratch that*, *delete that* | Borra la última frase dictada, con tantos Retroceso como caracteres escribió |
| *borra palabra*, *borrar palabra* | *delete word* | Ctrl+Retroceso (borra la palabra anterior al cursor) |
| *borra letra*, *borrar letra* | *delete letter* | Retroceso |
| *deshacer eso* | *undo that* | Ctrl+Z (en un terminal de Linux, suspende el programa en marcha) |
| *terminar dictado*, *parar dictado*, *fin del dictado* | *stop dictation*, *stop listening* | Terminar el dictado, como Ctrl+Alt+V |

- *Borra eso* solo borra la última frase de este dictado, escrita en los últimos 30 segundos, y solo
  si después no se ha escrito ni pulsado nada a través de AirKeys. Si no, la pantalla dice *Nada que
  borrar: tecleaste después* y no se envía nada. AirKeys no ve el teclado ni el ratón del propio PC:
  si los has usado entretanto, no la digas.
- Una orden justo después de un artículo o una palabra parecida (*el*, *la*, *un*, *a*, *en*…;
  *the*, *a*…), o justo antes de *de* / *of*, es una palabra normal: *a punto*, *en punto*, *punto
  de vista*, *que coma*, *a period of time*. Después de palabras que también pueden cerrar una frase
  (*este*, *ese*, *otro*…; *this*, *that*, *one*…) solo es una palabra una orden de una sola palabra
  o una que pulsa Enter: *este punto*, *that period*, pero *quieres este signo de interrogación* da
  *¿Quieres este?*.
- Con *Ligero*, si el reconocedor no está seguro de todas las palabras de una orden que pulsa Enter,
  Retroceso o Ctrl, se escriben las palabras: si se equivoca, que sea por el lado seguro. *Preciso*
  no dice cuán seguro está, así que con él esas órdenes siempre cuentan donde están permitidas:
  dilas a propósito, y usa *borra eso* si una frase salió mal.

### Nombres de productos

Los dos motores escriben mal *Cardputer* y *AirKeys* (en nuestras pruebas, *Ligero* llegó a
convertir *Cardputer* en una palabrota), y *M5Stack* puede salir separado en palabras. AirKeys
corrige las formas erróneas habituales, en
los dos idiomas y con los dos motores, antes de hacer nada más con la frase: en la pantalla (también
en las palabras en gris que se están oyendo) y en lo que se escribe.

| Se oye, por ejemplo | Se escribe |
| --- | --- |
| *carputer*, *card puter*, *carpulter*, *carputter* | `Cardputer` |
| *air keys*, *airkeys*, *aire kiss*, *airkis* | `AirKeys` |
| *m5 stack*, *eme cinco stack* | `M5Stack` |

Solo cuentan las palabras enteras (*my car keys* se queda como está), y el nombre conserva sus
propias mayúsculas al empezar una frase (`AirKeys`), después de una orden hablada y en mitad de la
frase. Sus palabras nunca se toman como una orden. En inglés, *air kiss* también se escribe como
`AirKeys`.

### Nivel del micrófono

El micrófono del CardputerZero graba la voz muy baja (en nuestras grabaciones, los picos quedaban
unos 35 dB por debajo del máximo), y con el audio bajo los reconocedores se equivocan más. Por eso el
proceso de voz ajusta el nivel él solo, antes del reconocedor y con los dos motores: sigue el sonido
más fuerte de los últimos 2,5 segundos y lleva la voz a más o menos la mitad del máximo, con una
ganancia de 1 a 16 veces que cambia con suavidad. Nunca sube la ganancia con silencio o con un ruido
débil, y el sonido nunca satura. Cada dictado empieza de nuevo: un final fuerte del anterior (como
el clic de la tecla al pararlo) no le baja el nivel.

Esto solo pasa en la memoria del proceso de voz: AirKeys nunca cambia el volumen del micrófono en el
sistema. El medidor de nivel de la pantalla del dictado muestra el nivel después de esa ganancia. En
nuestras pruebas, con él *Preciso* pasó de 12 a 7 palabras mal en 135; *Ligero* se equivocó más o
menos igual con él que sin él.

### El menú del dictado

**Dictado por voz** en el menú principal (Enter o →) lo abre, siempre sobre **Dictado**:

| Opción | Qué hace |
| --- | --- |
| **Descargar el modelo de voz** | Solo con el dictado activado y si aún no está su modelo. Enter sobre **Dictado** y sobre **Motor de voz** hace entonces lo mismo |
| **Dictar ahora** | Solo con el dictado activado y su modelo descargado: cierra el menú y empieza a dictar, como pulsar Ctrl+Alt+V |
| **Dictado** | *No*, *Español* o *Inglés*: el idioma en el que hablas |
| **Motor de voz** | *Preciso* (de serie) o *Ligero*: mira [El motor de voz](#el-motor-de-voz-preciso-o-ligero). Al cambiarlo, un modelo cargado sale de la memoria |
| **Órdenes habladas** | *Sí* (de serie) o *No* |
| **Pausar escritorio** | *Siempre* (de serie), *Preguntar* o *Nunca*: mira [Memoria y el escritorio HDMI](#memoria-y-el-escritorio-hdmi) |
| **Pausar también otras apps** | *Sí* (de serie) o *No*, según elegiste antes de la primera pausa: mira [Pausar también otras apps](#pausar-también-otras-apps) |
| **Modelo español (Preciso)**, **Modelo inglés (Preciso)**… | Los dos modelos del motor elegido, y los del otro motor mientras estén instalados (para poder borrarlos). Cada uno muestra lo que ocupa en la tarjeta SD, o *—* si no está. Enter lo descarga, o lo borra (pregunta antes, *Borrar el modelo inglés (Ligero)*; si está cargado, primero lo saca de la memoria) |
| **Cómo dictar** | Un recordatorio de las teclas y las órdenes |

Las pantallas que puede abrir Ctrl+Alt+V (la oferta de descargar un modelo, las preguntas sobre la
pausa del escritorio, borrar un modelo) no hacen caso a Enter (ni a D, en las preguntas sobre la
pausa) durante su primer segundo, para que una tecla que iba para el PC nunca empiece una descarga
ni pause el escritorio.

### Memoria y el escritorio HDMI

El modelo de voz necesita mucha de la memoria del CardputerZero mientras está cargado: unos 140 MB
libres con *Preciso* en español y 175 MB en inglés, y 125 y 150 MB con *Ligero*. El CardputerZero
también tiene en marcha su propio escritorio para una pantalla HDMI (LightDM, con labwc, el panel y
el gestor de archivos), aunque no haya ninguna pantalla conectada. En nuestras mediciones había unos
96 MB libres con ese escritorio en marcha y unos 142 MB con él en pausa. Con el escritorio en marcha,
el texto llegaba entre 7 y 11 segundos después de hablar en nuestras primeras pruebas (con
*Ligero*); con él en pausa, entre 2 y 4 segundos.

Por eso, de serie, **AirKeys pausa ese escritorio HDMI desde tu primer dictado hasta que cierras
AirKeys, y te avisa**:

- La primera vez, antes de pausar nada, una pantalla te pregunta qué pausar (*¿Qué se pausa al
  dictar?*): **Enter** pausa el escritorio y también *servicios de otras apps, que quizá no
  funcionen hasta que salgas* (la pantalla te manda a este README para ver la lista: está en [Pausar
  también otras apps](#pausar-también-otras-apps), con lo que se para mientras cada uno está en
  pausa), **D** pausa solo el escritorio, y los dos empiezan a dictar;
  **Esc** vuelve sin dictar y sin elegir, y la pantalla vuelve a salir en tu próximo dictado. Lo que
  elijas se guarda como **Pausar también otras apps** (puedes cambiarlo en el menú), y la pantalla
  no vuelve a salir. Con **Pausar escritorio** en *Preguntar*, la pantalla *¿Pausar el escritorio
  HDMI?* pregunta lo mismo la primera vez (Enter: con las otras apps, D: solo el escritorio), así
  que nunca salen dos pantallas seguidas. Con *Nunca*, o con una pantalla HDMI o un visor VNC/RDP
  conectado, no se pausa nada ni se pregunta nada. Si después la pausa falla, lo que elegiste se
  queda para la siguiente.
- Cada pausa muestra *Escritorio HDMI en pausa para dictar*. Mientras dura, la pantalla del dictado
  dice *Escritorio HDMI en pausa hasta salir de AirKeys*, y la opción **Pausar escritorio** del menú *En
  pausa ahora · vuelve al salir de AirKeys*.
- **Qué cierra**: LightDM y la sesión de escritorio que abrió él solo, con **todas las apps abiertas
  en ese escritorio**: se cierran, no se congelan, así que lo que no hayas guardado en ellas se
  pierde. La pantalla del propio CardputerZero (APPLaunch y AirKeys) no forma parte de ese
  escritorio.
- **Vuelve solo** (*Escritorio HDMI reanudado*) cuando sales de AirKeys (también cuando se
  actualiza o falla); cuando pones **Pausar escritorio** en *Nunca*; cuando se conecta una pantalla
  HDMI, y si AirKeys deja de responder durante unos 5 minutos. No hay límite de tiempo: sigue en
  pausa mientras AirKeys esté abierto, también entre un dictado y otro, cuando el modelo sale de la
  memoria (5 minutos después del último dictado) o cuando quitas el dictado o cambias su idioma o su
  motor: mientras usas AirKeys no necesitas el escritorio, y cada vez que vuelve a arrancar cuesta
  tiempo y memoria. Es el propio systemd quien vuelve a arrancar LightDM, así que también vuelve si
  AirKeys muere, y no cambia nada de forma permanente: al reiniciar el CardputerZero, el escritorio
  arranca como siempre.
- **Nunca se pausa** con una pantalla HDMI conectada, con un visor VNC o RDP conectado a ese
  escritorio, ni en un sistema sin LightDM. Entonces el dictado funciona sin la pausa, más lento si
  falta memoria (*Pantalla HDMI en uso: el escritorio sigue*, o *Escritorio en uso por VNC/RDP:
  sigue*).
- **Esc (o Ctrl+Alt+V) mientras la pantalla dice *Pausando el escritorio…*** cancela el dictado,
  no la pausa: el escritorio se pausa igual (*Escritorio HDMI en pausa para dictar*) y sigue en
  pausa hasta que sales de AirKeys. Pon **Pausar escritorio** en *Nunca* para que vuelva.
- **Si conectas una pantalla HDMI** con el escritorio en pausa, primero termina el dictado y el
  modelo sale de la memoria, y después vuelve el escritorio (*HDMI conectado: dictado parado*). Lo
  que dijiste no se pierde: el dictado en curso termina como con Ctrl+Alt+V (lo que oyó se escribe,
  y el escritorio vuelve unos segundos después, más si el reconocimiento iba con retraso), el texto
  que se está escribiendo nunca se corta, y si el PC se había desconectado, Enter sigue escribiendo
  lo que no le llegó. Solo si el modelo aún se está cargando se para al momento.
- Cuando el escritorio vuelve con un modelo cargado (AirKeys dejó de responder,
  `sudo airkeys-zero-desktop resume`, o **Pausar escritorio** en *Nunca*), el modelo solo sigue en
  la memoria si también se habría cargado con el escritorio en marcha; si no, el dictado en curso
  termina (lo que dijiste se escribe igual: *Dictado parado: poca memoria*; si el PC se había
  desconectado, Enter sigue escribiendo lo que no le llegó), el modelo sale de la memoria y se
  vuelve a cargar en tu siguiente dictado. Solo si ya queda muy poca memoria, o el
  modelo aún se está cargando, se para al momento. Tras `resume` (o una pausa que terminó sin
  AirKeys), AirKeys vuelve a pausar el escritorio en tu siguiente dictado (salvo con una pantalla
  HDMI o un visor VNC/RDP conectado).
- **Justo después de abrir AirKeys** (si lo vuelves a abrir nada más cerrarlo, o tras una
  actualización), la pausa anterior puede estar terminando aún: el primer dictado espera al
  escritorio (*Esperando al escritorio…*, hasta 15 segundos) y luego lo pausa como siempre. Si el
  escritorio tarda más, ese dictado va sin la pausa y el siguiente la hace. AirKeys no puede
  distinguirlo de LightDM simplemente parado (a mano, o porque falló): en sus primeros 15 segundos
  un dictado también espera entonces, salvo con **Pausar escritorio** en *Nunca*, que nunca lo
  espera.
- Se hace mediante sudo, como el ajuste de Bluetooth: en un CardputerZero de serie no hace falta
  contraseña; si no, AirKeys te pide la de tu usuario del CardputerZero (*Para pausar el escritorio
  HDMI (sudo).*). Cómo se hace: [SECURITY.md](SECURITY.md#the-desktop-pause) (en inglés).

**Pausar escritorio** en el menú del dictado:

| Valor | Qué pasa |
| --- | --- |
| *Siempre* (de serie) | Se pausa en tu primer dictado, siempre que se pueda, aunque haya memoria suficiente (el reconocimiento va más al día), hasta que cierras AirKeys. |
| *Preguntar* | Solo cuando falta memoria, una pantalla (*¿Pausar el escritorio HDMI?*) dice cuánta hay libre y cuánta necesita el dictado. Enter lo pausa; Esc sigue sin la pausa (más lento) o, si la memoria no llega de ninguna manera, cancela. La respuesta se recuerda hasta que cierras AirKeys. |
| *Nunca* | Nunca se pausa; si lo eliges con el escritorio en pausa, vuelve al momento. Con poca memoria, la pantalla dice *Poca RAM libre: irá más lento*; con demasiado poca, el dictado no empieza (*Poca memoria para dictar*). |

Antes de cargar el modelo, AirKeys mira la memoria libre, la swap y la presión de memoria frente a lo
que necesita ese modelo, y si no hay bastante no lo carga (*Poca memoria para dictar*) en lugar de
dejar que el CardputerZero se cuelgue; si el modelo del otro motor sí cargaría con esa memoria, la
pantalla lo dice (*O prueba el motor Ligero en el menú.*). Con el modelo cargado vuelve a mirarlo
cada 2 segundos, y para
el dictado y saca el modelo de la memoria (*Dictado parado: poca memoria*) si la swap de la tarjeta
SD empieza a llenarse, el sistema se atasca por falta de memoria o quedan menos de 24 MB libres. Si
aun así el sistema se queda sin memoria, el kernel para primero el proceso de voz, antes que AirKeys,
su servicio Bluetooth o APPLaunch.

### Pausar también otras apps

**Pausar también otras apps**, en el menú del dictado (*Sí* de serie, pero lo eliges antes de la
primera pausa, mira [más arriba](#memoria-y-el-escritorio-hdmi); la línea de debajo dice *Servicios
de otras apps hasta salir (ver README)*), añade a la pausa del escritorio algunos servicios en
segundo plano de otras apps. El dictado no los necesita, y pausarlos también dio hasta unos 12 MB
más de memoria libre y unos 50 MB menos de swap en nuestras mediciones (con el escritorio en pausa,
antes de cargar el modelo); libera memoria, no procesador. Solo se pausan los que están instalados y
en marcha, y no uno que necesiten otros servicios en marcha (pararlo los pararía también, y no
volverían): ese sigue en marcha, y el log de AirKeys lo dice.

Esta es la lista a la que remiten las pantallas: ellas solo dicen *servicios de otras apps*, y esta
tabla nombra cada uno y lo que se para mientras está en pausa.

| Servicio | Qué es | Mientras está en pausa |
| --- | --- | --- |
| RaspyJack (`raspyjack-webui`, `raspyjack-device`) | La página web de RaspyJack y su servicio en segundo plano | La página web de RaspyJack no abre, y una tarea que estuviera haciendo en segundo plano se para |
| Caddy (`caddy`) | Un servidor web (RaspyJack lo usa) | Las páginas web que sirve el CardputerZero no abren |
| Desk Mode (`cz-desk-mode`) | Arranca el escritorio de Desk Mode al conectar una pantalla HDMI | Nada: con una pantalla HDMI conectada no hay pausa, y al conectar una, la pausa termina |
| lldpd (`lldpd`) | Anuncia el CardputerZero al switch de una red por cable (LLDP) | Al cabo de un rato el switch deja de mostrar el CardputerZero; la conexión de red en sí no depende de él |

- **Vuelven solos**, junto con el escritorio HDMI y en los mismos casos: cuando AirKeys se cierra o
  falla, cuando pones **Pausar escritorio** en *Nunca*, cuando se conecta una pantalla HDMI, si
  AirKeys deja de responder durante unos 5 minutos, y al volver a arrancar el CardputerZero.
  Cambiar esta opción con ellos en
  pausa vale para la siguiente pausa. systemd vuelve a
  arrancar exactamente los servicios que se pausaron, en orden inverso, y lo intenta una vez más si
  alguno no arranca. No se cambia nada en el disco: nunca se desactivan. Un dictado que empiezas
  mientras aún están volviendo los espera (*Esperando al escritorio…*, hasta 15 segundos) antes de
  pausar nada otra vez.
- **Solo con la pausa del escritorio**: nunca con **Pausar escritorio** en *Nunca*, nunca con una
  pantalla HDMI o un visor VNC/RDP conectado, y con *Preguntar* solo si aceptas la pausa. Con
  **Pausar escritorio** en *Nunca*, la línea de debajo de la opción dice *Solo si Pausar escritorio
  no está en Nunca*.
- Si se pausó alguno, los avisos dicen *Escritorio HDMI y otras apps en pausa* y *Escritorio HDMI y
  otras apps de vuelta*, y la pantalla del dictado *Escritorio HDMI y otras apps en pausa*; si no
  había ninguno en marcha, solo nombran el escritorio. La pantalla de la primera vez dice
  *servicios de otras apps, que quizá no funcionen hasta que salgas* y remite a la lista de más
  arriba (en *¿Pausar el escritorio HDMI?*, la primera vez: *Enter pausa también servicios de
  otras apps hasta salir (lista en el README)*), y después *¿Pausar el escritorio HDMI?* dice *se
  paran servicios de otras apps* siempre que la opción está activada. Ninguna pantalla nombra los
  servicios.
- Un servicio que no se para (o tarda más de 4 segundos) no detiene el dictado: sigue en marcha, o
  vuelve con los demás. Con esta opción, AirKeys espera hasta 55 segundos a la pausa en lugar de 30.
  Lo que dijo systemctl va al log de AirKeys, y el log de cada servicio (`journalctl -u <servicio>`)
  dice por qué falló.
- AirKeys nunca pausa el audio Bluetooth, PipeWire (el micrófono), la red, SSH, Avahi ni el
  launcher.
- Con la opción activada, AirKeys ejecuta `sudo airkeys-zero-desktop pause extra alive` en lugar
  de `pause alive`. Cómo se hace: [SECURITY.md](SECURITY.md#also-pause-other-apps) (en inglés).

### Cuando el reconocimiento se retrasa

Mientras dictas, AirKeys también mira cuánto va el reconocimiento por detrás de tu voz. Ir con
retraso no para el dictado: el reconocimiento se pone al día en las pausas entre tus frases.

- Con *Preciso*, a partir de 2,5 segundos de retraso la pantalla dice *Voy con retraso: haz una
  pausa y me pongo al día*. *Preciso* reconoce en pasos de 1 segundo, así que hasta un segundo de
  retraso es normal en él. Mientras va con retraso (también con lo que dijiste mientras se cargaba
  el modelo), da pasos más largos, de hasta 2 segundos de voz cada vez, que gastan menos procesador
  por segundo de voz, y vuelve a los pasos de 1 segundo en cuanto se pone al día. Se retrasa cuando
  hablas mucho rato sin pausas, o cuando otros programas mantienen ocupado el procesador: mira
  [Solución de problemas](docs/TROUBLESHOOTING.es.md#voy-con-retraso-haz-una-pausa-y-me-pongo-al-día).
- Con *Ligero*, que se retrasa sobre todo cuando falta memoria, a partir de 1,5 segundos la pantalla
  dice *Va lento: el Cardputer anda justo de memoria*.
- Solo si el reconocimiento llega a ir 24 segundos por detrás, AirKeys termina el dictado, como con
  Ctrl+Alt+V, mucho antes de que el proceso de voz tenga que perder lo que dijiste: el micrófono se
  cierra y lo que ya oyó se escribe igual (*Iba con retraso: prueba el motor Ligero* con *Preciso*,
  *Dictado parado: poca memoria* con *Ligero*). El modelo sigue cargado.

Lo que dijiste mientras se cargaba el modelo no cuenta como retraso mientras el reconocimiento lo
pone al día; si no llega a ponerse al día, la pantalla lo dice como mucho unos 15 segundos después
de que el modelo esté listo (unos 25 segundos con *Preciso*, cuyos pasos más largos mientras se pone
al día hacen que su retraso varíe más).

### Privacidad del dictado

- **Desactivado de serie.** Con el dictado desactivado no hay proceso de voz ni modelo en memoria,
  AirKeys nunca abre el micrófono y Ctrl+Alt+V va al PC.
- **El micrófono** solo está abierto mientras se ve el micrófono rojo arriba en la pantalla: desde
  que empiezas a dictar (también mientras se carga el modelo) hasta que la frase termina. Mientras
  tanto la pantalla sigue encendida. AirKeys graba a través de PipeWire (`pw-record`) y nunca cambia
  el volumen del micrófono en el sistema (el [nivel automático](#nivel-del-micrófono) solo amplifica
  el audio dentro del proceso de voz). Otras apps del CardputerZero pueden usar el micrófono por su
  cuenta: esto solo describe a AirKeys.
- **El audio** va del grabador, por una tubería, a la memoria del proceso de voz y al reconocedor.
  Nunca se escribe en un archivo, ni se anota en el log, ni se envía.
- **El texto reconocido** solo se escribe en tu PC. La última frase y las palabras que se están
  oyendo se muestran en pantalla y solo se guardan en memoria (el texto que no llegó al PC, como
  mucho 60 segundos, para volver a escribirlo); nunca se guardan en disco ni van al log. El log solo
  dice qué falló (códigos de error y los mensajes del propio motor de voz) y cifras de la memoria y
  del modelo (memoria y swap libres, lo que necesita y usa el modelo, cuánto tardó en cargarse),
  nunca lo que dijiste.
- **Internet** solo se usa para descargar un modelo, una vez por modelo, y solo después de pulsar
  Enter en su pantalla de descarga. Viene de las propias releases de AirKeys Zero en GitHub por HTTPS
  (`voice-models-2` para *Preciso* y `voice-models-1` para *Ligero*; `github.com`, que redirige la
  descarga a `release-assets.githubusercontent.com`), y la petición solo se identifica como
  `AirKeys-Zero/<versión>`; como en cualquier descarga, GitHub ve tu dirección IP. Los modelos de
  *Preciso* son los modelos *tiny streaming* oficiales de Moonshine Voice, de Moonshine AI (Useful
  Sensors, Inc.), con licencia MIT, comprimidos en un zip junto con su licencia; los de *Ligero* son
  los modelos pequeños oficiales de Vosk, de Alpha Cephei Inc., con licencia Apache-2.0. Unos y
  otros, sin cambios. El código de AirKeys fija su tamaño y su SHA-256 exactos, y los de cada archivo
  que contienen, y rechaza cualquier otra cosa. Después no se vuelve a descargar ni a comprobar nada
  de los modelos, y el reconocimiento nunca usa la red.
- **Los modelos** se guardan en `~/.local/share/airkeys-zero/models`, que solo puede leer tu
  usuario. Se borran desde el menú del dictado.

Cómo se aísla el proceso de voz y cómo se comprueban los modelos y las bibliotecas de voz:
[SECURITY.md](SECURITY.md#voice-dictation) (en inglés).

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
- **Para quitarla**: Menú > Dispositivos > **Coexistencia WiFi/BT** → Enter → *¿Quitar la
  coexistencia?* → Enter. Igual que el ajuste de Bluetooth, se hace mediante sudo (sin contraseña en
  un CardputerZero de serie). El chip recupera al momento sus propios valores y el servicio deja de
  arrancar. Enter sobre la opción (que ahora dice *No*) la vuelve a activar. Si en ese momento el
  chip no puede recuperar sus valores, AirKeys dice *Quitada; del todo al reiniciar*: el servicio ya
  no vuelve a arrancar y el chip recupera sus propios valores cuando el CardputerZero se reinicia.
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

- **Búsqueda automática** (Menú > General > **Buscar actualizaciones**: *Auto*, la opción por
  defecto): mientras AirKeys está abierta, como mucho una vez al día, consulta la lista pública de
  apps de la Store. Si hay una versión más reciente de AirKeys, la cabecera muestra una marca verde
  **↑ X**, sale un aviso una sola vez y aparece **Actualizar a X** al principio del menú. Con
  AirKeys cerrada no se comprueba nada.
- **Buscar ahora**: Enter sobre **Buscar actualizaciones** o sobre **Versión** (también con la
  búsqueda automática en *No*). Si encuentra una AirKeys más reciente, el menú salta arriba del
  todo, a **Actualizar a X** (o a **AirKeys X está en la Store**, si solo la puede instalar la app
  Store).
- **Actualizar** (no en Gh0st OS): Enter sobre **Actualizar a X** y otra vez Enter. AirKeys vuelve a consultar la
  Store, descarga el paquete, lo comprueba y lo instala; después se reinicia sola y dice
  *Actualizado a X*. Si sudo necesita tu contraseña, AirKeys te pide la de tu usuario del
  CardputerZero, como en el ajuste de Bluetooth (en un CardputerZero de serie no hace falta).
  Una barra muestra cuánto lleva la actualización entera, con su porcentaje, y encima lo que está
  haciendo. Mientras tanto no puedes escribir en el PC; no apagues el CardputerZero. Con menos del 15 % de
  batería (y sin cargar) te pide que lo cargues antes.
- **Desactivarlo**: en Menú > General, selecciona **Buscar actualizaciones** y pulsa ← o → hasta
  que diga *No*. AirKeys ya no se conecta a internet por su cuenta.
- Siempre puedes actualizar desde la app Store: **Installed → AirKeys Zero**, Enter y después **7**.
  Si la Store tiene una AirKeys más reciente que AirKeys no puede instalar por sí misma (en
  [Gh0st OS](#gh0st-os), siempre), el menú muestra **AirKeys X está en la Store** en vez de
  **Actualizar a X**: actualízala allí.

**Privacidad.** Aparte de la descarga única de un modelo de dictado que tú pides (mira
[Privacidad del dictado](#privacidad-del-dictado)), internet solo se usa para comprobar si la Store
de CardputerZero tiene una versión más reciente de AirKeys: se descarga la lista pública de apps de
la Store (unos 0,3 MB) por HTTPS desde los servidores de la Store (o su réplica en China), como mucho
una vez al día mientras AirKeys está abierta (si falla, se vuelve a intentar una hora después), o
cuando lo compruebas a mano. Si eliges actualizar, AirKeys vuelve a leer la lista, descarga el
paquete nuevo de los archivos oficiales de versiones de la Store (en GitHub o en su réplica en China)
y lo comprueba antes de instalarlo. No se envía nada de lo que escribes, ningún dato de cuenta ni
identificador del dispositivo, ni nada sobre tu PC. Puedes desactivar la comprobación en Menú >
General, y el código es abierto.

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

Si se había hecho el [ajuste de Bluetooth](#bluetooth-no-hay-nada-que-ajustar), al desinstalar
AirKeys se deshace (los teclados y ratones Bluetooth clásicos vuelven a poder conectarse al
CardputerZero) y el Bluetooth se reinicia una vez, así que los demás dispositivos Bluetooth se
desconectan un momento. Se quedan, incluso tras `sudo apt purge airkeys-zero`:
`/var/lib/airkeys-zero` (los PC emparejados con AirKeys y su sistema), `~/.config/airkeys-zero` (tus
ajustes y las notas de la búsqueda de actualizaciones) y el usuario de sistema `airkeys-zero`
(Debian conserva los usuarios de sistema de los paquetes desinstalados). Para borrar los dos
primeros: `sudo rm -r /var/lib/airkeys-zero` y `rm -r ~/.config/airkeys-zero`. Quita también
**AirKeys Zero** de la configuración Bluetooth de tus PC.

Al desinstalar AirKeys se quedan los modelos de dictado que descargaste (31 y 44 MB el español y el
inglés de *Preciso*, 58 y 68 MB los de *Ligero*), porque los paquetes nunca tocan tu carpeta
personal: bórralos antes en **Dictado por voz** → la opción del modelo (por ejemplo **Modelo español
(Preciso)**) → Enter, o después con `rm -r ~/.local/share/airkeys-zero`. Un escritorio HDMI en pausa,
y cualquier app pausada con él, vuelve en cuanto AirKeys se cierra.

Al desinstalar AirKeys también se para su servicio de coexistencia, el chip de radio recupera sus
propios valores de coexistencia WiFi/Bluetooth (si en ese momento no puede, los recupera cuando el
CardputerZero se reinicia) y se borran los archivos del servicio, incluida la marca de *quitada*
`/etc/airkeys-zero/coex-off` si habías quitado la coexistencia.

## Documentación

- [Solución de problemas](docs/TROUBLESHOOTING.es.md): emparejar (Windows, Linux y Android), reconectar,
  símbolos que salen mal, el chip Bluetooth, la coexistencia WiFi/Bluetooth, actualizaciones, el
  dictado por voz, deriva del ratón, logs.
- [Contribuir](CONTRIBUTING.md) (en inglés): entorno de desarrollo, pruebas en el dispositivo, versiones.
- [Seguridad](SECURITY.md) (en inglés): modelo de emparejamiento, privilegios, actualizaciones,
  dictado por voz y cómo informar de fallos.
- [Historial de cambios](CHANGELOG.md) (en inglés).

## Cómo funciona

- `airkeys/app.py`: la app de pantalla. Captura el teclado del Cardputer, dibuja en el LCD, lee el IMU
  y envía informes HID al servicio por `/run/airkeys-zero/hid.sock` (solo grupo `input`).
- `airkeys/daemon.py`: servicio de systemd (usuario sin privilegios `airkeys-zero`). Registra el
  registro SDP de HID y un agente de emparejamiento en BlueZ (el agente solo mientras el modo
  emparejamiento está activo), gestiona los canales L2CAP de HID y recuerda los PC emparejados y el
  sistema de cada uno.
- `airkeys/keymap.py`: códigos de tecla del CardputerZero → códigos HID, incluida la capa Sym, la
  traducción a distribución española/US y lo poco que Linux y Android escriben distinto. `airkeys/hidp.py`:
  descriptor HID, registro SDP y protocolo HIDP. `airkeys/motion.py`: algoritmos de ratón aéreo e
  inclinación.
- `airkeys/btsetup.py` + `airkeys-zero-bluetooth`: el ajuste de Bluetooth, que normalmente no
  hace falta ([por qué](#bluetooth-no-hay-nada-que-ajustar)). `airkeysd` dice cuándo sí y, solo cuando
  se lo pides, la app ejecuta el ayudante con sudo para aplicarlo o deshacerlo.
- `airkeys/btcoex.py` + `airkeys-zero-coex.service`: la coexistencia WiFi/Bluetooth. El servicio (sin
  root, solo con `CAP_NET_ADMIN` y sin red IP) lee y cambia los tres valores de coexistencia del chip
  con la orden de fabricante del driver WiFi por netlink (lo mismo que envía `iw dev wlan0 vendor`) y
  deja su informe en `/run/airkeys-zero-coex/status.json`. La app y `airkeysd` solo leen ese informe;
  `airkeys-zero-bluetooth coex-off` / `coex-on` la quitan y la activan como root.
- `airkeys/store.py` + `airkeys/updater.py`: la búsqueda de actualizaciones. La app de pantalla
  (nunca el servicio) lee la lista pública de apps de la Store por HTTPS. `airkeys/update_root.py` +
  `airkeys-zero-update`: el ayudante de root que la app ejecuta con sudo para actualizar; descarga,
  comprueba e instala el paquete por su cuenta.
- `airkeys/voice.py` + `airkeys/dictation.py`: el dictado por voz en la app: la vigilancia de la
  memoria, el proceso de voz y la escritura, y las reglas del texto (órdenes habladas, espacios y
  mayúsculas). El texto dictado va a `airkeysd` en un mensaje por cada tanda de informes de teclado,
  y `airkeysd` los escribe en el PC a un ritmo fijo (12 ms por informe), para que no se pierda ningún
  carácter.
- `airkeys/voice_worker.py` + `airkeys/moonshinelib.py` + `airkeys/vosklib.py` +
  `airkeys-zero-voice`: el proceso de voz. La app solo lo arranca con el dictado activado, para el
  motor elegido, y habla con él en líneas JSON. Graba con `pw-record` de PipeWire, ajusta el nivel
  del micrófono y reconoce con la biblioteca de voz que trae el paquete, mediante ctypes: Moonshine
  Voice (`/usr/lib/airkeys-zero/moonshine/libmoonshine.so`, con la biblioteca de ONNX Runtime a su
  lado) o Vosk (`/usr/lib/airkeys-zero/libvosk.so`). Nada más carga esas bibliotecas.
- `airkeys/voicemodels.py`: descarga, comprueba e instala los modelos de voz de los dos motores
  (tamaños y SHA-256 fijados en el código).
- `airkeys/desktop.py` + `airkeys-zero-desktop`: la pausa del escritorio HDMI. La app ejecuta el
  ayudante con sudo; para LightDM (y, con *Pausar también otras apps*, los servicios de más arriba)
  dentro de una unidad temporal de systemd, y systemd los vuelve a arrancar en cuanto la app lo
  suelta (o deja de enviar su señal de vida durante unos 5 minutos).

## Compilar

```sh
python3 -m unittest discover -s tests     # tests (en cualquier sistema)
bash scripts/fetch-vosk.sh                # .cache/vosk/libvosk.so, la biblioteca de Vosk fijada (curl, python3)
bash scripts/fetch-moonshine.sh           # .cache/moonshine/, las bibliotecas fijadas de Moonshine Voice
bash scripts/build-deb.sh                 # dist/airkeys-zero_<versión>_arm64.deb (necesita dpkg-deb)
```

`build-deb.sh` ejecuta él mismo los dos scripts de descarga; solo descargan lo que no está ya en la
caché con el SHA-256 correcto. Sin red, dales copias locales de los wheels fijados con
`VOSK_FROM=<wheel> MOONSHINE_FROM=<wheel> bash scripts/build-deb.sh`.

Desde Windows, `scripts/deploy.ps1` copia el código al Cardputer, construye el paquete allí y lo
instala. GitHub Actions construye el `.deb` en cada push.

## Licencia

MIT. Ver [LICENSE](LICENSE).

Las bibliotecas de voz del paquete conservan sus propias licencias: Vosk y Kaldi (Apache-2.0),
Moonshine Voice y ONNX Runtime (MIT), y el código que llevan dentro (entre otros Eigen, con la
MPL-2.0). Están todas, con sus fuentes, en
[packaging/THIRD-PARTY-NOTICES](packaging/THIRD-PARTY-NOTICES), que se instala con el paquete en
`/usr/share/doc/airkeys-zero/` junto con los avisos de terceros del propio ONNX Runtime.
