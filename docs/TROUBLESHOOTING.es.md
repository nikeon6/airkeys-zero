# Solución de problemas

[Read in English](TROUBLESHOOTING.md)

## El PC no encuentra «AirKeys Zero»

- AirKeys dice primero si algo falla aquí: *Bluetooth apagado: ve a Settings*
  ([más abajo](#airkeys-dice-bluetooth-apagado-ve-a-settings)), *El servicio de AirKeys está parado*
  ([más abajo](#airkeys-dice-el-servicio-de-airkeys-está-parado)) o, rara vez, *Falta el ajuste de
  Bluetooth* ([más abajo](#airkeys-dice-falta-el-ajuste-de-bluetooth)).
- Abre AirKeys Zero, pulsa **Ctrl+Alt+Esc**, elige **Emparejar un PC nuevo** y el sistema del PC. El
  CardputerZero solo es visible mientras la pantalla de emparejamiento muestra la cuenta atrás
  (3 minutos). Acércalo al PC.
- Windows: usa **Configuración → Bluetooth y dispositivos → Agregar dispositivo → Bluetooth** (no
  «Todo lo demás»).
- Linux: deja abierta la página de Bluetooth de la configuración (GNOME) o la ventana *Emparejar
  dispositivo…* (KDE) mientras AirKeys muestra la cuenta atrás; en Blueman pulsa *Buscar*; en
  `bluetoothctl` ejecuta `scan on`. El Bluetooth del PC tiene que estar encendido y sin bloquear:
  `rfkill list` no debe decir `Soft blocked: yes` (se arregla con `rfkill unblock bluetooth`) y
  `bluetoothctl show` debe decir `Powered: yes`.
- Android: **Ajustes → Dispositivos conectados → Emparejar nuevo dispositivo**, y deja esa página
  abierta mientras AirKeys muestra la cuenta atrás.
- Si el PC ya tiene AirKeys Zero en su lista de antes, quítalo allí primero.
- *Servicio Bluetooth parado* en rojo significa que el propio Bluetooth del CardputerZero no está en
  marcha: reinicia el CardputerZero, o mira `systemctl status bluetooth`. AirKeys se vuelve a preparar
  sola cuando vuelve.

## Estaba emparejado pero ya no conecta

- Pulsa cualquier tecla en AirKeys Zero: avisa al último PC automáticamente, como un teclado Bluetooth
  de verdad. Si lo desconectaste en AirKeys, solo lo hace Enter, o elegirlo en Menú > Dispositivos.
- Si el PC muestra AirKeys Zero como emparejado pero nunca como conectado, quita **AirKeys Zero** de
  los dispositivos Bluetooth del PC, abre Menú > Dispositivos en AirKeys, pulsa → sobre ese PC,
  elige **Olvidar este dispositivo** y vuelve a emparejar. (*Olvidar este dispositivo* solo hace que
  el PC borre también el emparejamiento si está conectado en ese momento.)
- Si desde entonces cambiaste la microSD del CardputerZero o su sistema, mira
  [El PC tiene un emparejamiento antiguo de AirKeys Zero](#el-pc-tiene-un-emparejamiento-antiguo-de-airkeys-zero).
- En Linux, mira también [Linux empareja pero no escribe o no se reconecta](#linux-empareja-pero-no-escribe-o-no-se-reconecta).

## El PC tiene un emparejamiento antiguo de AirKeys Zero

Los emparejamientos se guardan en la microSD, pero la dirección Bluetooth del CardputerZero no cambia
nunca. Cuando cambias la tarjeta, instalas otro sistema o vuelves a grabar la imagen, el PC sigue
teniendo **AirKeys Zero** en su lista y prueba con el emparejamiento antiguo, que el CardputerZero ya
no tiene. El PC se rinde sin un mensaje útil (Windows simplemente no conecta), y puede que no muestre
AirKeys Zero al agregar un dispositivo, porque ya lo tiene.

Con la pantalla de emparejamiento abierta, AirKeys lo detecta y dice *… tiene un emparejamiento
antiguo de AirKeys Zero*.

1. Quita **AirKeys Zero** en el PC:
   - Windows 11: **Configuración → Bluetooth y dispositivos → Dispositivos**, los tres puntos a su
     lado, **Quitar dispositivo**.
   - Windows 10: **Configuración → Dispositivos → Bluetooth y otros dispositivos**, haz clic en él,
     **Quitar dispositivo**.
   - Linux: en la configuración Bluetooth, o `bluetoothctl remove <dirección>`.
   - Un teléfono: en sus ajustes de Bluetooth, *Olvidar* o *Desvincular*.
2. En AirKeys elige **Emparejar un PC nuevo** y vuelve a añadirlo en el PC.

Si usas dos tarjetas por turnos, hay que hacerlo en cada cambio: un PC guarda un solo emparejamiento
por dirección Bluetooth.

## Se emparejó, pero no abrió el teclado

El PC se emparejó, pero no abrió la parte de teclado de la conexión. En Windows, su controlador de
teclado Bluetooth se puede quedar atascado: Windows dice entonces *Conectado*, pero no llega nada de
lo que escribes. AirKeys sigue llamando al PC mientras la pantalla de emparejamiento está abierta, y
el PC ya está en Menú > Dispositivos. Si no se conecta en unos segundos:

1. Quita **AirKeys Zero** de los dispositivos Bluetooth del PC y vuelve a añadirlo. Si el PC dice
   entonces que no se pudo emparejar, mira el apartado siguiente.
2. Si sigue igual, apaga y enciende el Bluetooth del PC, o reinícialo. Después elige el PC en
   Menú > Dispositivos.

Si antes se acaba el tiempo, AirKeys dice *Se acabó el tiempo sin conectar con …*: el PC sigue en
Menú > Dispositivos, y con Enter sobre él se le vuelve a llamar. (*Se acabó el tiempo: no se conectó
nada*: no se emparejó ningún dispositivo en los 3 minutos. *Se interrumpió: empareja otra vez*: el
servicio de AirKeys lo terminó antes, o no pudo empezarlo.)

## Volver a emparejar un PC falla sin ningún mensaje

Cuando AirKeys ya conoce un PC y ese PC ha perdido su parte del emparejamiento (quitaste AirKeys Zero
de su configuración Bluetooth, reinstalaste su sistema o arrancaste el otro sistema de un PC con
arranque dual), volver a emparejarlo puede fallar sin ningún mensaje en AirKeys, o el PC solo dice que
no se pudo emparejar. El CardputerZero aún guarda el emparejamiento antiguo de esa dirección Bluetooth
y rechaza uno nuevo.

En la pantalla de emparejamiento, AirKeys lo detecta, quita su emparejamiento antiguo y dice *Ya casi:
añade AirKeys Zero otra vez en …*. Añádelo otra vez en el PC: esta vez funciona. Si no ves eso:

1. En AirKeys abre Menú > Dispositivos, pulsa → sobre ese PC y elige **Olvidar este dispositivo**.
2. Quita también **AirKeys Zero** de la configuración Bluetooth del PC, si sigue apareciendo.
3. Vuelve a elegir **Emparejar un PC nuevo**.

Si ese PC no está en Menú > Dispositivos (se emparejó con el CardputerZero para otra cosa, por
ejemplo para usarlo como altavoz), quítalo a mano en el CardputerZero: `sudo bluetoothctl devices`
muestra los dispositivos emparejados con sus nombres y después
`sudo bluetoothctl remove <dirección>` lo borra.

## Emparejar un segundo PC

AirKeys recuerda varios PC pero escribe en uno cada vez. Al elegir **Emparejar un PC nuevo** se
desconecta el actual, y el nuevo pasa a ser el activo en cuanto se empareja. Si cancelas el
emparejamiento (Esc) antes de que se haya emparejado alguno, se reconecta el anterior.

## Cambiar a otro dispositivo

Abre Menú > Dispositivos (**Ctrl+Alt+Esc, ↓, Enter**), selecciona el dispositivo y pulsa Enter:
AirKeys suelta el conectado y llama a ese. Si no se conecta, AirKeys dice por qué:

| Mensaje | Qué hacer |
| --- | --- |
| *… no responde: ¿está encendido y cerca?* | Está apagado, en suspensión, demasiado lejos o con el Bluetooth apagado. Enciéndelo o despiértalo, acércalo y vuelve a elegirlo. |
| *… no aceptó: abre sus ajustes de Bluetooth* | Respondió, pero no aceptó la conexión. Abre sus ajustes de Bluetooth y pulsa **Conectar** sobre AirKeys Zero. En Linux, mira también el apartado siguiente. |
| *… ya no está emparejado: olvídalo y emparéjalo* | El emparejamiento se borró en uno de los dos lados (por ejemplo en los ajustes de Bluetooth del escritorio), o cada uno tiene uno distinto. Pulsa → sobre él, elige **Olvidar este dispositivo** y vuelve a emparejarlo (quita antes AirKeys Zero en ese dispositivo). |

También puedes conectar desde el otro dispositivo: desconecta el actual (Enter sobre él en Menú >
Dispositivos: **Ctrl+Alt+Esc, ↓, Enter, Enter**) y pulsa **Conectar** sobre AirKeys Zero en los
ajustes de Bluetooth del otro. Mientras haya un dispositivo conectado, o al que AirKeys esté
llamando porque lo elegiste, los demás se rechazan. También el que acabas de desconectar, durante 20
segundos.

## Linux empareja pero no escribe o no se reconecta

- El PC tiene que confiar en AirKeys Zero o puede rechazarlo cuando se reconecta. GNOME y KDE lo hacen
  al emparejar desde su configuración; en `bluetoothctl` ejecuta `trust <dirección>` y en Blueman
  elige *Confiar*.
- El servicio Bluetooth del PC necesita su plugin `input`, que las distribuciones de escritorio traen
  activado. En el PC, `journalctl -b -u bluetooth` muestra por qué se rechazó la conexión del teclado.
- Si no, abre Menú > Dispositivos en AirKeys, pulsa → sobre ese PC, elige **Olvidar este
  dispositivo**, quita AirKeys Zero en el PC y vuelve a emparejar.

## `~`, `€` u otros símbolos salen mal en Linux

- En AirKeys, **Sistema del PC** (Menú > General) tiene que decir **Linux** para este PC (los PC
  emparejados antes de AirKeys 0.2.0 cuentan como Windows) y la **Distribución del PC** (Menú >
  Teclado del PC) tiene que coincidir con la del PC.
- Con **Español (España)**, la distribución del PC tiene que ser *Español* a secas o *Español
  (Windows)*. Con *Español (tilde muerta)* o *Español (sin teclas muertas)*, `~` sale con un espacio
  de más detrás (con *sin teclas muertas*, también `^` y `` ` ``). *Español (Latinoamérica)* es otra
  distribución y no está soportada.
- AltGr tiene que seguir en la tecla Alt derecha, como viene de serie. Una opción como *Alt derecho
  nunca elige el tercer nivel* estropea todos los símbolos que necesitan AltGr
  (`|` `@` `#` `~` `€` `[` `]` `{` `}` `\`).
- `€` es **Ctrl+Alt+E** (o 5) y `¬` es **Ctrl+Alt+6**, solo con la distribución española. `~` se
  escribe como tecla muerta seguida de un espacio, igual que en Windows. Por eso, con el sistema Linux
  y la distribución española, Ctrl+Alt+1-6 y Ctrl+Alt+E no llegan al PC como atajos (igual que en
  Windows).

## Elegí mal el sistema al emparejar

Abre el menú, elige **General**, selecciona **Sistema del PC** y pulsa ← o → (o Enter) para cambiar
entre Windows, Linux y Android. (Un móvil emparejado con una versión anterior cuenta como Windows o
Linux: elige ahí Android.) Cambia el PC conectado o, si no hay ninguno, el último; con varios PC la
línea de abajo dice cuál (*Se aplica a: …*). Si no hay ningún PC emparejado, dice *Primero empareja
un PC*. En modo teclado la pantalla principal muestra el sistema.

## Arranque dual (Windows y Linux en el mismo PC)

Los dos sistemas usan la misma dirección Bluetooth del PC, pero cada uno guarda su propio
emparejamiento, así que AirKeys solo puede estar emparejado con uno de ellos a la vez. Antes de
cambiar, con el sistema actual conectado, abre Menú > Dispositivos, pulsa → sobre ese PC y elige
**Olvidar este dispositivo** (ese sistema también borra su emparejamiento); luego arranca el otro
sistema y elige **Emparejar un PC nuevo** con ese sistema.
Si ya cambiaste sin olvidarlo, mira
[Volver a emparejar un PC falla sin ningún mensaje](#volver-a-emparejar-un-pc-falla-sin-ningún-mensaje)
(y, más adelante, quita AirKeys Zero de la configuración Bluetooth del primer sistema antes de
volver a emparejarlo).

## Los símbolos salen mal (p. ej. `@` escribe `"`)

AirKeys tiene que saber qué distribución de teclado usa el PC. En Menú > Teclado del PC de AirKeys
pon **Distribución del PC** en **Español (España)** o **Inglés (EE. UU.)** según la del PC, y
comprueba que el **Sistema del PC** (Menú > General: Windows, Linux o Android) es el correcto para ese PC.
AirKeys solo pregunta la distribución una vez, la primera vez que emparejas un PC sin haber cambiado
ningún ajuste. Las letras y los números funcionan con cualquier distribución; solo dependen de ella
los símbolos de la capa Sym. En Linux, mira también el apartado de `~` y `€` de más arriba.

En un móvil Android, la distribución está en los ajustes del móvil, en **Teclado físico**, con AirKeys
conectada: elige allí la misma que en AirKeys (mira [Android](../README.es.md#android)). Con español en
AirKeys e inglés en el móvil, por ejemplo, los símbolos salen mal.

## El ratón aéreo deriva o va al revés

- Deja el CardputerZero quieto un segundo y pulsa **R** en modo ratón para recalibrar el giroscopio.
  AirKeys también corrige solo la deriva lenta cuando el dispositivo está quieto.
- Usa **Invertir ejes** (Menú > Ratón) si arriba/abajo o izquierda/derecha van al revés según cómo
  lo sujetes.
- **Sensibilidad** (1-10) cambia la velocidad; la velocidad del puntero del PC también influye.

## La pantalla se apaga

Es a propósito: tras el tiempo de inactividad del launcher (30 s por defecto) AirKeys apaga la
pantalla para ahorrar batería. El teclado y el ratón siguen funcionando y cualquier tecla la enciende.
Mientras el micrófono está abierto para el dictado por voz, la pantalla sigue encendida. En Gh0st OS es
igual: con AirKeys delante, el sistema no oscurece ni bloquea el dispositivo por su cuenta.

## Se quedan teclas pulsadas en el PC

No debería pasar nunca (AirKeys suelta todo al cambiar de pantalla, salir o perder la conexión). Si
pasa, pulsa y suelta esa tecla otra vez y, por favor,
[abre un issue](https://github.com/nikeon6/airkeys-zero/issues) con los logs de abajo.

## AirKeys dice «Falta el ajuste de Bluetooth»

Normalmente no hace falta ningún ajuste ([por qué](../README.es.md#bluetooth-no-hay-nada-que-ajustar)).
AirKeys lo pide en dos casos, porque entonces los PC no pueden conectarse a ella:

- El servicio de AirKeys no pudo arrancar antes que `bluetoothd`. Reinicia el CardputerZero:
  normalmente basta con eso.
- Hay un teclado, ratón o mando Bluetooth clásico emparejado con el CardputerZero, y aún ningún PC con
  AirKeys. El ajuste los deja fuera, así que decides tú. Si ya no usas ese dispositivo, quítalo en los
  ajustes de Bluetooth del CardputerZero y reinicia el CardputerZero.

Para hacer el ajuste, una sola vez: abre el menú, elige **Dispositivos**, después **Ajuste de
Bluetooth** (dice *Pendiente*), y pulsa Enter. En Gh0st OS, AirKeys muestra el comando que hay que
escribir en Terminal. En un CardputerZero de serie no hace falta contraseña. Si tu usuario la
necesita para sudo, AirKeys te pide la de tu usuario del CardputerZero (la que pide `sudo`); se le
pasa directamente a `sudo` y nunca se muestra ni se guarda. Si tu usuario no puede usar sudo, un
administrador puede ejecutar `sudo airkeys-zero-bluetooth enable`. AirKeys te lo propone cada vez
que se abre mientras haga falta. Justo después, la línea de estado dice *Preparando el Bluetooth…*
unos segundos mientras el Bluetooth se reinicia.

Si hiciste el ajuste con una versión anterior, puedes dejarlo o deshacerlo (Menú > Dispositivos >
**Ajuste de Bluetooth**): AirKeys funciona de las dos formas.

## AirKeys dice «El servicio de AirKeys está parado»

La parte de AirKeys que mantiene la conexión Bluetooth en segundo plano no está en marcha. Reinicia el
CardputerZero. Si lo sigue diciendo, arráncala en un terminal con
`sudo systemctl enable --now airkeys-zero`; `systemctl status airkeys-zero` dice por qué no arranca. En
Gh0st OS, AirKeys muestra el comando que hay que escribir en Terminal, y sigue sola cuando vuelves.

## AirKeys dice «Canales HID ocupados (ajuste BT)»

El ajuste de Bluetooth está hecho, pero otra cosa en el CardputerZero sigue ocupando el perfil o los
canales de teclado (HID) del Bluetooth, así que los PC no pueden conectarse a AirKeys.
`journalctl -u airkeys-zero -n 20` dice qué está ocupado. Cierra el programa que lo usa o reinicia
el CardputerZero; AirKeys lo vuelve a intentar sola al menos cada 30 segundos.

## AirKeys dice «Canales HID no disponibles»

El servicio de AirKeys no puede abrir los canales de teclado (HID) del Bluetooth, y no porque otro
programa los ocupe. En un CardputerZero no debería pasar: al servicio le falta el permiso con el que
se instala (por ejemplo, se cambió su unidad de systemd) o el sistema no tiene soporte de Bluetooth.
`journalctl -u airkeys-zero -n 20` dice por qué. Quitar tus cambios al servicio `airkeys-zero`, o
reinstalar AirKeys desde la Store, arregla el permiso; AirKeys lo vuelve a intentar sola al menos
cada 30 segundos.

## AirKeys dice «Bluetooth apagado: ve a Settings»

El Bluetooth del CardputerZero está apagado, así que ningún PC puede ver AirKeys ni conectarse. Abre
la app **Settings** del sistema (no el menú de AirKeys), entra en **Bluetooth** y actívalo. AirKeys se
da cuenta solo en unos segundos. En Gh0st OS el Bluetooth está apagado hasta que lo activas ahí, y su
app Keyboard lo vuelve a apagar al cerrarse si antes estaba apagado. En un terminal, `bluetoothctl
show` debe decir `Powered: yes`. AirKeys nunca desbloquea la radio por su cuenta.

## AirKeys deja de escribir o no conecta («El chip Bluetooth no responde»)

El propio chip Bluetooth del CardputerZero puede dejar de responder. El Bluetooth y AirKeys siguen
en marcha, pero nada llega al PC, pulsar teclas no reconecta y solo reiniciar el chip (o el
CardputerZero) lo arregla. Ha pasado con un PC conectado, y alguna actualización lo ha encontrado
así al reiniciar AirKeys.

**Por qué pasa y qué hace que pase menos.** El CardputerZero tiene un único chip, con una sola radio
y una sola antena, para el WiFi y para el Bluetooth, y los ajustes de serie del chip traen quitada la
coexistencia WiFi/Bluetooth (que los dos se turnen la radio). Sin ella, el WiFi corrompe las tramas
Bluetooth cuando está ocupado y, si el PC reproduce su sonido por el CardputerZero, el chip puede
bloquearse: todos los bloqueos de los que se conoce la hora ocurrieron mientras el PC reproducía (o
empezaba a reproducir) su sonido por él con el WiFi en 2,4 GHz, y en una prueba sin coexistencia,
cambiar el sonido del PC al CardputerZero bloqueó el chip en menos de 4 minutos. Desde la 0.2.1,
AirKeys activa la coexistencia de serie; con ella, el chip no se bloqueó en nuestras pruebas (mira
[Coexistencia WiFi/Bluetooth](../README.es.md#coexistencia-wifibluetooth)). Así que:

- Deja la **Coexistencia WiFi/BT** activada: su opción en Menú > Dispositivos tiene que decir *Sí*.
  Si dice *No* o *Pendiente*, mira [La opción «Coexistencia WiFi/BT» del
  menú](#la-opción-coexistencia-wifibt-del-menú).
- Si aun así el chip se bloquea, elige los altavoces del propio PC en lugar del CardputerZero en la
  configuración de sonido del PC (en Windows: **Configuración > Sistema > Sonido > Salida**; mira
  también [El PC muestra el CardputerZero como altavoz](#el-pc-muestra-el-cardputerzero-como-altavoz)).
  Un adaptador WiFi USB de 5 GHz para el WiFi del CardputerZero (en lugar de su WiFi integrado), o
  apagar su WiFi, también evita que el chip se comparta.

**Lo que hace AirKeys sola.** El servicio de AirKeys le pregunta al chip su versión unos segundos
después de que el Bluetooth esté listo; con un PC conectado, cada minuto, y al escribir o mover el
ratón si el chip no ha contestado en los últimos 10 segundos; y cuando una reconexión o una llamada
al Bluetooth no recibe respuesta a tiempo. Si el chip no contesta dos veces seguidas (3 segundos
cada una), AirKeys lo da por bloqueado y corta la conexión con el PC (que de todos modos no recibe
nada a través de un chip bloqueado):

- Si la app de AirKeys está abierta, reinicia el chip ella sola: la línea de estado dice
  *Reiniciando el chip Bluetooth…* y después *Chip Bluetooth reiniciado*, y AirKeys vuelve a conectar
  con el último PC. Lo hace como mucho dos veces por hora, con sudo sin contraseña (nunca muestra la
  pantalla de contraseña para esto), y solo desde la pantalla principal o el menú. Reiniciar el chip
  corta todas las conexiones Bluetooth del CardputerZero (auriculares, un móvil que lo usa de
  altavoz), que en ese momento tampoco funcionan. Mientras escribes, AirKeys se da cuenta entre 6 y
  16 segundos después de la primera tecla que no llega, y reiniciar y reconectar lleva entre 10 y
  15 segundos más; una conexión sin uso se comprueba cada minuto, así que normalmente queda
  arreglado antes de que lo notes.
- Tras una actualización instalada desde la app Store o con `apt`, el paquete también comprueba el
  chip 45 segundos después de reiniciar el servicio de AirKeys, como root, y lo reinicia solo si no
  contesta dos veces. Eso funciona aunque AirKeys esté cerrada.

**Cuándo te pregunta.** Si sudo necesita contraseña, si el chip se bloquea por tercera vez en una
hora o si un reinicio falló, la línea de estado dice *El chip Bluetooth no responde* en rojo, con
*Enter: reiniciar el chip* debajo. Deja de escribir y pulsa Enter (o elige **Reiniciar chip
Bluetooth** arriba del menú); AirKeys te pide la contraseña solo si sudo la necesita. Reiniciarlo
tarda hasta 20 segundos. Enter solo lo hace cuando el mensaje lleva 2 segundos en pantalla sin que
pulses otra tecla (ni, en modo ratón, hagas clic ni muevas el puntero), así que el Enter con el que
terminas una línea que estás escribiendo llega al PC como siempre.

**«Reinicia el CardputerZero.»** AirKeys lo dice cuando reiniciar el chip ha fallado dos veces,
cuando un reinicio fallido ha dejado el Bluetooth sin adaptador, o cuando el chip Bluetooth no es uno
que pueda reiniciar (solo puede con un chip en un puerto serie, como el del propio CardputerZero).
En Gh0st OS dice siempre esto, porque allí las apps no pueden reiniciar el chip. Reiniciar el
CardputerZero siempre lo arregla.

A mano, por SSH: `sudo airkeys-zero-bluetooth reset-controller`. Para ver qué pasó:
`journalctl -u airkeys-zero | grep -i controller` (las comprobaciones del servicio),
`journalctl -u airkeys-zero-btcheck` (la comprobación tras una actualización) y
`journalctl --user -u APPLaunch.service | grep 'bluetooth chip'` (los reinicios de la app, con su hora
y resultado). La línea del servicio que dice que el chip no responde y la de cada reinicio automático
terminan con el estado de la coexistencia en ese momento, por ejemplo `WiFi/BT coexistence: on since
21:04 (1/30000/20000)`. Si el estado empieza por `on` (también `on by the chip's own settings`),
estaba aplicada. Cualquier otra cosa (`off`, `pending`, `waiting`, `error`, `mode on, rest pending`)
indica que no lo estaba, o solo en parte.

## AirKeys dice «Otro ajuste del Bluetooth lo anula»

Otro ajuste de `bluetooth.service` en el CardputerZero (un archivo de systemd, por ejemplo creado
con `systemctl edit bluetooth`) decide cómo arranca `bluetoothd`, así que el ajuste de AirKeys no
tiene efecto. Ejecuta `systemctl cat bluetooth` para ver qué archivo es. Después bórralo o añade
`--noplugin=input` a su línea `ExecStart=`, y repite el ajuste de Bluetooth. Si el mensaje sale al
restaurar el Bluetooth normal, es ese archivo el que mantiene apagado el plugin de entrada: quítale
`--noplugin=input` (o borra el archivo) y reinicia el Bluetooth.

## Mi teclado o mando Bluetooth ya no se conecta al CardputerZero

Solo les puede pasar a los teclados, ratones y mandos Bluetooth *clásicos*; los BLE y el audio
Bluetooth no cambian.

- **Si el ajuste de Bluetooth está hecho** (Menú > Dispositivos > **Ajuste de Bluetooth** dice
  *Hecho*), los clásicos no pueden conectarse **al** CardputerZero. Deshazlo: pulsa Enter en esa fila, o
  ejecuta `sudo airkeys-zero-bluetooth disable`. AirKeys normalmente funciona sin él.
- **Sin el ajuste**, uno clásico llega a AirKeys cuando se reconecta, y AirKeys le pide al Bluetooth que
  lo llame él. Si no vuelve, conéctalo desde los ajustes de Bluetooth del CardputerZero. Uno que solo se
  conecta por sí mismo, y no responde a ninguna llamada, puede no conectarse mientras AirKeys esté
  instalada: para usarlo, desinstala AirKeys Zero.

## El PC muestra el CardputerZero como altavoz

Es el audio Bluetooth (A2DP) del propio CardputerZero, no AirKeys. Si el PC cambia el sonido a él,
vuelve a elegir tu salida habitual: en Windows en **Configuración > Sistema > Sonido > Salida** (o en
el icono del altavoz de la barra de tareas) y en Linux en la configuración de sonido. El sonido que
se envía al CardputerZero comparte su chip de radio con AirKeys y con el WiFi del CardputerZero. Sin
la coexistencia WiFi/BT, bloqueó el chip Bluetooth en pocos minutos en nuestras pruebas; con ella
activada (como viene de serie), el sonido iba bien y el chip no se bloqueó (mira
[más arriba](#airkeys-deja-de-escribir-o-no-conecta-el-chip-bluetooth-no-responde)). Si quieres usar
el CardputerZero como altavoz, deja la coexistencia activada.

## El ratón aéreo va a tirones o el sonido del CardputerZero se entrecorta

Comprueba que la **Coexistencia WiFi/BT** de AirKeys (Menú > Dispositivos) dice *Sí*. Sin ella, el
WiFi del propio CardputerZero corrompe tramas Bluetooth cada vez que está ocupado: el puntero se
para un momento, un arrastre se suelta y el sonido que se envía al CardputerZero se entrecorta. En
nuestras pruebas eso fueron cientos de tramas corruptas por minuto mientras el PC enviaba su sonido
al CardputerZero, y ninguna con la coexistencia activada. El kernel las anota; para contarlas desde
el último arranque:

```sh
sudo journalctl -k -b | grep -c 'Unexpected continuation frame'
```

Si la opción dice *Sí* y la cuenta sigue subiendo, mira `airkeys-zero-bluetooth coex-status` (en el
apartado siguiente). Con la coexistencia activada, el Bluetooth también tiene que esperar su turno de
vez en cuando, así que un puntero solo un poco irregular, sin esos errores, no es algo que la
coexistencia cambie.

## La opción «Coexistencia WiFi/BT» del menú

La opción (la última de Menú > Dispositivos) solo aparece con el chip WiFi integrado del
CardputerZero. Su valor y la línea de debajo significan:

| Opción | Línea de debajo | Qué significa |
| --- | --- | --- |
| *Sí* | *El WiFi y el Bluetooth se turnan la radio.* | Aplicada. |
| *Sí* | *Se aplica cuando el WiFi integrado se conecte.* | El WiFi no está conectado (apagado, o encendido pero sin conectar a una red). El chip solo conserva dos de los tres valores si se ponen con el WiFi conectado, así que el servicio los pone en cuanto se conecta. No hay que hacer nada. |
| *Sí* | *El chip WiFi ya la tiene activada.* | El chip ya tenía la coexistencia activada antes de AirKeys (puesta a mano o en un futuro archivo de ajustes del chip), así que AirKeys no la toca ni puede quitarla. |
| *No* | *El WiFi y el Bluetooth se turnan la radio.* | La quitaste tú. Enter la vuelve a activar. |
| *Pendiente* | *Aún no se aplica: lo sigue intentando.* | El servicio funciona, pero el chip no aceptó el ajuste (entero, o dos de los valores con el WiFi conectado) o alguien se lo sigue cambiando. El servicio lo vuelve a intentar a los 5 s, 30 s y 2 minutos, y después cada 10 minutos; si los valores cambian más de 20 veces en una hora, espera al menos 10 minutos. Enter solo lo dice. |
| *Pendiente* | *Aún no se aplica: Enter lo reintenta.* | El servicio no está en marcha (falló o se paró). Enter lo vuelve a arrancar, mediante sudo, como `sudo airkeys-zero-bluetooth coex-on`. |

El servicio de coexistencia arranca cada vez que arranca el servicio Bluetooth de AirKeys. Instalar o
actualizar el paquete lo reinicia solo si ya está en marcha; nunca lo arranca por su cuenta. Parar el
Bluetooth o el servicio de AirKeys no lo para. Si el CardputerZero se reinicia con el servicio de
AirKeys desactivado (o con el Bluetooth apagado), no arranca, y la opción dice *Pendiente* con *Aún
no se aplica: Enter lo reintenta.*: Enter lo arranca. Para ver qué pasó:

```sh
airkeys-zero-bluetooth coex-status                     # lo último que dijo el servicio (sin sudo)
journalctl -u airkeys-zero-coex -n 30 --no-pager       # el log del servicio
cat /run/airkeys-zero-coex/status.json                 # su informe completo
```

Lo que puede responder al quitarla o activarla:

| Mensaje | Qué significa |
| --- | --- |
| *Coexistencia WiFi/BT activada* | Hecho. |
| *Guardado: se aplica al conectar el WiFi* | Está activada, y el servicio pone el resto cuando el WiFi integrado se conecte. |
| *Coexistencia WiFi/BT quitada* | Hecho: el chip ha recuperado sus propios valores. (Si la quitas con el WiFi sin conectar, solo vuelve en el momento el ajuste que activa o quita la coexistencia: el chip solo conserva dos de los valores si se ponen con el WiFi conectado. Esos dos siguen siendo los de AirKeys hasta que el CardputerZero se reinicie, lo que no cambia nada, porque con la coexistencia quitada no se usan.) |
| *Quitada; del todo al reiniciar* | Queda quitada desde ahora y su servicio ya no vuelve a arrancar, pero el chip no ha podido recuperar sus valores en este momento (por ejemplo, porque no contestó). Los recupera cuando el CardputerZero se reinicie. Mientras tanto no pasa nada malo: el chip simplemente sigue con la coexistencia activada hasta entonces. |
| *No se pudo aplicar el cambio.* | Al activarla: no funcionó. AirKeys sigue funcionando como antes. `journalctl -u airkeys-zero-coex` (y `sudo airkeys-zero-bluetooth coex-on` en un terminal) dice por qué. Si el servicio está en marcha y lo sigue intentando solo, AirKeys dice *Aún no se aplica: lo sigue intentando.* en su lugar y vuelve al menú. Al quitarla: no se pudo cambiar nada. |
| *Solo para el WiFi propio del CardputerZero.* | Al activarla: no se encontró el chip WiFi del CardputerZero, así que no se cambió nada. |
| *Tardó demasiado; quizá siga aplicándose.* | Al activarla: sudo o el ayudante no terminaron en un minuto. Vuelve a abrir Menú > Dispositivos dentro de un momento: la opción muestra cómo acabó. (Al quitarla dice *Quitada; del todo al reiniciar*.) |

Los mensajes de contraseña y de sudo son los mismos que en el
[ajuste de Bluetooth](#airkeys-dice-falta-el-ajuste-de-bluetooth). Si tu usuario no puede usar sudo,
un administrador puede ejecutar `sudo airkeys-zero-bluetooth coex-off` o `coex-on`. Mientras AirKeys
reinicia el chip Bluetooth o instala una actualización, la opción solo avisa de que está ocupada:
vuelve a probar cuando termine.

## El WiFi y el Bluetooth comparten la radio

El WiFi y el Bluetooth del CardputerZero comparten una sola radio de 2,4 GHz. Con la coexistencia
WiFi/BT activada, el chip les da turnos para que el Bluetooth vaya estable (por ejemplo, mientras el
PC envía su sonido al CardputerZero). Si quieres probar el WiFi sin ella durante un rato, quita la
coexistencia en Menú > Dispositivos y vuelve a activarla después; mientras tanto el Bluetooth va
menos estable. Un adaptador WiFi USB de 5 GHz evita compartir la radio.

## No aparece el aviso de actualización

- La búsqueda solo se hace mientras AirKeys está abierta, como mucho una vez al día (una hora
  después si un intento falla), y solo si **Buscar actualizaciones** (Menú > General) dice *Auto*.
  Espera mientras estás en modo ratón, en las pantallas de emparejar, de ajuste o de actualización,
  o mientras el CardputerZero no tiene conexión de red.
- El aviso sale una vez por versión, en la pantalla principal o en el menú y con la pantalla
  encendida. Después siguen la marca verde **↑ X** de la cabecera y la opción **Actualizar a X** del
  menú.
- Para buscar en el momento, pulsa Enter sobre Menú > General > **Buscar actualizaciones**.
- Una versión nueva que la Store aún está revisando solo se ofrece cuando se aprueba.
- AirKeys no vuelve a ofrecer una versión cuya descarga no superó las comprobaciones: actualiza desde
  la app Store. Desde entonces esa versión aparece como **AirKeys X está en la Store**.
- Un **AirKeys X está en la Store** amarillo al principio del menú (y el aviso único *AirKeys X: usa
  la app Store*) significa que la Store tiene una versión más reciente que AirKeys no
  puede instalar por sí misma: actualízala desde la app Store (mira *Buscar actualizaciones* más
  abajo). En Gh0st OS es siempre así: allí las apps no tienen permisos de administrador.

## «Buscar actualizaciones» dice…

| Mensaje | Qué significa |
| --- | --- |
| *AirKeys X está al día* | La Store no tiene una versión más reciente. |
| *Actualización X disponible* | **Actualizar a X** está ahora al principio del menú. |
| *AirKeys X: usa la app Store* | La Store tiene una versión más reciente que AirKeys no instala por sí misma: su dirección de descarga no es una que AirKeys conozca (por ejemplo, la Store movió sus archivos o es una versión para otra arquitectura), su tamaño o sus sumas de comprobación no son los que AirKeys acepta (por ejemplo, un paquete de más de 50 MB) o su descarga ya no superó las comprobaciones de AirKeys una vez. AirKeys nunca la descarga ni la instala: no aparece **Actualizar a X**. Ahora **AirKeys X está en la Store** está al principio del menú. Actualiza desde la app Store: **Installed → AirKeys Zero**, Enter y después **7**. |
| *Sin conexión: no se pudo buscar* | No se pudo llegar a ninguno de los servidores de la Store: no hay red, no hay DNS o la fecha y la hora están mal (HTTPS las necesita; el CardputerZero pone su reloj en hora por la red). También pasa si faltan los certificados de CA del sistema: instálalos con `sudo apt install ca-certificates`. |
| *No se pudo buscar actualizaciones* | Un servidor contestó, pero no con la lista de apps: por ejemplo, la página de inicio de sesión de una wifi pública, un error del servidor o una redirección a una dirección HTTP sin cifrar, que AirKeys rechaza. Vuelve a probar más tarde. |

AirKeys no usa la configuración de proxy, para que el instalador de root nunca tome del entorno de
dónde descargar. En una red que solo sale a internet por un proxy, actualiza desde la app Store.

## La pantalla de actualización

Una barra muestra cuánto lleva la actualización entera, con su porcentaje al lado; la línea de
encima dice qué está haciendo: *Consultando la Store…*, *Iniciando el instalador…* (sudo),
*Descargando X…* y *Comprobando la descarga…*, *Preparando la instalación…*, *Instalando…* y
*Reiniciando AirKeys…*. La descarga y la instalación también muestran su propio porcentaje junto a
su nombre. Cuando un paso no tiene nada que contar, la barra sigue avanzando despacio y salta
adelante cuando llega un avance real; se queda un poco antes del final de cada paso hasta que ese
paso termina, y nunca retrocede.

*Tarda un poco; es normal* aparece cuando un paso tarda bastante más de lo habitual: por ejemplo
*Preparando la instalación…* mientras `apt-get` lee todas las listas de paquetes del sistema (solo
se usa cuando la versión nueva necesita un paquete que aún no está instalado; si no, `dpkg` la
instala directamente), mientras otra instalación ocupa el sistema de paquetes (AirKeys espera hasta
2 minutos) o una descarga en una red lenta. También aparece cuando el porcentaje de un paso lleva un
rato sin moverse, por ejemplo mientras `apt-get` termina sus tareas posteriores a la instalación.
Deja el CardputerZero encendido y espera; en cuanto sudo arranca el instalador, nada lo para.

## La actualización se para con un error

La pantalla de error dice qué falló y, debajo, *Vuelve a probar luego desde el menú.* o
*Actualízala desde la app Store.* Enter o Esc vuelven al menú.

| Mensaje | Qué significa | Qué hacer |
| --- | --- | --- |
| *Batería baja: cárgala primero.* | Menos del 15 % de batería y sin cargar. | Cárgala y vuelve a probar. |
| *Sin conexión con la Store.* | Antes de instalar, AirKeys vuelve a consultar la Store y no pudo llegar a ella. | Revisa la red (y la fecha y la hora, y que esté instalado `ca-certificates`) y vuelve a probar. |
| *Esa actualización ya no se ofrece.* | La Store ya no ofrece una versión más reciente que la instalada (se retiró o ya está instalada), o su versión más reciente solo se puede instalar desde la app Store (entonces la pantalla también dice *Actualízala desde la app Store.*). | Nada: la opción del menú desaparece. En el segundo caso, actualiza desde la app Store. |
| *Hay otra instalación en curso.* | Hay otra actualización de AirKeys en marcha o el sistema de paquetes está ocupado (la app Store, `apt` o las actualizaciones automáticas del sistema están instalando algo); AirKeys esperó 2 minutos. | Espera a que termine y vuelve a probar. |
| *Falló la descarga.* | El instalador no pudo descargar la lista de apps de la Store o el paquete (también prueba el mismo paquete desde el otro servidor de la Store), o el archivo descargado no tenía el tamaño que indica la Store. | Vuelve a probar más tarde. |
| *La descarga no superó las comprobaciones.* | Las sumas de comprobación o los datos del paquete descargado no coinciden con lo que indica la Store. No se instaló nada y AirKeys no volverá a ofrecer esa versión. | Actualiza desde la app Store y, por favor, [abre un issue](https://github.com/nikeon6/airkeys-zero/issues). |
| *Falló la instalación.* | `dpkg` o `apt-get` no pudo instalar el paquete (por ejemplo, falta una dependencia, no hay espacio libre, falló un script de instalación o habría tenido que desinstalar otro paquete, algo que AirKeys nunca le deja hacer). AirKeys nunca intenta reparar el sistema de paquetes por su cuenta. | Mira los logs de abajo. Si sigue instalada la versión anterior (*Actualizar a X* sigue en el menú), basta con volver a probar. Si no, el paquete puede haber quedado a medio instalar: actualiza desde la app Store o, por SSH, ejecuta `sudo dpkg --configure -a` y `sudo apt-get -f install`. |
| *sudo no respondió a tiempo.* | sudo no arrancó el instalador en 90 segundos. | Vuelve a probar; si se repite, comprueba por SSH que `sudo true` funciona. |
| *Contraseña incorrecta* | La contraseña fue incorrecta tres veces. | Usa la contraseña de tu usuario del CardputerZero (la que pide `sudo`). |
| *Tu usuario no puede usar sudo.* | Tu usuario no tiene permiso para usar sudo. | Pide a un administrador que actualice AirKeys (app Store o `sudo apt install`). |
| *Tu contraseña o cuenta ha caducado.* | sudo rechaza la contraseña o la cuenta caducada. | Cambia la contraseña (`passwd`, por SSH) y vuelve a probar. |
| *No se encuentra sudo o el ayudante.* | No están `/usr/bin/sudo` o `/usr/bin/airkeys-zero-update`. | Actualiza o reinstala AirKeys Zero desde la app Store, o instala `sudo`. |
| *No se pudo actualizar.* | Cualquier otro error. | Vuelve a probar más tarde; si sigue fallando, mira los logs y actualiza desde la app Store. |

*Actualización cancelada* significa que pulsaste Esc mientras AirKeys aún consultaba la Store o
esperaba a sudo: no cambió nada. En cuanto sudo arranca el instalador, Esc ya no hace nada y AirKeys
nunca lo para.

## La actualización se interrumpió

- Si AirKeys se cierra durante la instalación (por ejemplo, porque lo cierra el launcher), la
  instalación termina igualmente; la próxima vez que abras AirKeys dirá *Actualizado a X*. *AirKeys
  se cerrará al acabar la actualización* significa que se le pidió cerrarse: lo hará sola en cuanto
  la actualización quede instalada.
- *Actualizado a X. Abre AirKeys otra vez.*: la actualización se instaló pero AirKeys no pudo reiniciarse
  sola. Vuelve a abrirla desde APPLaunch.
- Si el CardputerZero se apagó durante la instalación (por ejemplo, porque se quedó sin batería), el
  paquete puede quedar a medio instalar. Por SSH
  ejecuta `sudo dpkg --configure -a` y después `sudo apt-get -f install`, o reinstala AirKeys Zero
  desde la app Store.

## Actualizar a mano

- En la app Store: **Installed → AirKeys Zero**, Enter y después **7**.
- O descarga el paquete de la
  [página de versiones](https://github.com/nikeon6/airkeys-zero/releases) y ejecuta
  `sudo apt install ./airkeys-zero_X_arm64.deb` en el CardputerZero
  (`airkeys-zero_X_all.deb` en las versiones anteriores a la 0.3.0).

## Ctrl+Alt+V no dicta

Ctrl+Alt+V solo dicta mientras **Dictado** (Menú > Dictado por voz) dice *Español* o *Inglés*; con
*No* llega al PC como siempre. Con el dictado activado:

| Lo que ves | Qué significa |
| --- | --- |
| La pantalla de descarga (*Modelo …: … MB, una vez.*) | El motor de voz elegido aún no tiene modelo para ese idioma: la primera vez, y también después de cambiar **Motor de voz** en el menú del dictado. Enter lo descarga (mira [Falla la descarga del modelo de voz](#falla-la-descarga-del-modelo-de-voz)). |
| *Primero empareja un PC* | El dictado escribe en un PC emparejado: empareja uno antes. |
| *Servicio Bluetooth parado*, *El servicio de AirKeys está parado*, *Bluetooth apagado: ve a Settings* o *Falta el ajuste de Bluetooth* | Lo mismo que sin dictado: mira [El PC no encuentra «AirKeys Zero»](#el-pc-no-encuentra-airkeys-zero). |
| *Desconectado* y *Enter conectar · Esc menú* | Desconectaste el PC en AirKeys, y el dictado tampoco lo llama. Pulsa Enter para conectarlo y después Ctrl+Alt+V. |
| *No se pudo conectar con …* | El PC no estaba conectado, AirKeys lo llamó durante 20 segundos y no se conectó. Despierta el PC, comprueba que su Bluetooth está encendido, o pulsa una tecla para reconectar y vuelve a probar. |
| *Reinicia AirKeys para dictar* | Mira [más abajo](#reinicia-airkeys-para-dictar). |
| *¿Pausar el escritorio HDMI?*, *¿Qué se pausa al dictar?* o *Poca memoria para dictar* | Pantallas de memoria antes de cargar el modelo: mira [Memoria y el escritorio HDMI](../README.es.md#memoria-y-el-escritorio-hdmi) y [más abajo](#poca-memoria-para-dictar-o-dictado-parado-poca-memoria). La lista de los *servicios de otras apps* que mencionan está en [Pausar también otras apps](../README.es.md#pausar-también-otras-apps). |

## «Reinicia AirKeys para dictar»

AirKeys se actualizó mientras estaba abierta (por ejemplo desde la app Store o con `apt`), así que la
app que está en marcha y las partes recién instaladas son de versiones distintas: el proceso de voz,
o el servicio Bluetooth, que es quien escribe el texto dictado. (Un proceso de voz que responde con
otro motor de voz distinto del elegido también cuenta como otra versión.) Cierra AirKeys
(Ctrl+Alt+Q) y vuelve a abrirla desde APPLaunch. Si lo sigue diciendo, el servicio Bluetooth sigue
siendo el antiguo: reinícialo con `sudo systemctl restart airkeys-zero` o reinicia el
CardputerZero.

## Falla la descarga del modelo de voz

Cada modelo viene de las propias releases de AirKeys Zero en GitHub, por HTTPS: `voice-models-2`
para los modelos del motor *Preciso* y `voice-models-1` para los de *Ligero* (`github.com`, que pasa
la descarga a `release-assets.githubusercontent.com`). La pantalla de descarga dice qué modelo es,
su tamaño y su licencia (*Release de AirKeys Zero en GitHub · MIT*, o *Apache-2.0*), y qué falló;
Enter vuelve a intentarlo y Esc vuelve atrás.

| Mensaje | Qué significa | Qué hacer |
| --- | --- | --- |
| *Sin conexión: no se pudo descargar.* | No se pudo llegar a GitHub: no hay red, no hay DNS, la fecha y la hora están mal (HTTPS las necesita), faltan los certificados de CA, o la red solo sale a internet por un proxy (AirKeys no usa la configuración de proxy). | Revisa la red, la fecha y la hora y `sudo apt install ca-certificates`, y pulsa Enter. Desde una red que bloquea GitHub no se puede descargar ningún modelo. |
| *Falta espacio: libera 71 MB y reintenta.* | Para instalarlo hacen falta esos MB libres en la tarjeta SD, porque durante un momento están a la vez la descarga y el modelo descomprimido: 71 MB para el modelo español de *Preciso*, 96 MB para el inglés, y 110 y 122 MB para los de *Ligero*. | Compruébalo con `df -h ~`, libera espacio (borrar un modelo que ya no uses, desde el menú del dictado, también ayuda) y pulsa Enter. |
| *La descarga no es la esperada: reintenta.* | Lo que llegó no tiene el tamaño o el SHA-256 que espera AirKeys, o un archivo de dentro no coincide: por ejemplo, una descarga cortada, o la página de inicio de sesión de una wifi en lugar del archivo. No se instaló nada. | Pulsa Enter. Si se repite en una red que funciona bien, por favor [abre un issue](https://github.com/nikeon6/airkeys-zero/issues). |
| *No se pudo instalar el modelo.* | Cualquier otra cosa, por ejemplo que no se puede escribir en la carpeta de los modelos. | Comprueba que `~/.local/share/airkeys-zero` es de tu usuario (`ls -ld ~/.local/share/airkeys-zero`) y pulsa Enter. |
| *Descarga cancelada* | Pulsaste Esc. Lo descargado se borra. | Nada. |

Una descarga cortada (por ejemplo, porque el CardputerZero se apagó) no deja nada que se pueda usar:
AirKeys borra sus restos en el siguiente intento. AirKeys solo instala los modelos que ella misma
descarga y comprueba; un modelo copiado a mano en esa carpeta no se usa.

## «Micro no disponible»

*Micro no disponible: ¿otra app lo usa?* (o el aviso *Micro no disponible*) significa que el
grabador no arrancó, se paró o no dio sonido durante 3 segundos. AirKeys graba a través de PipeWire
con `pw-record`.

- Puede que otro programa esté usando el micrófono: ciérralo y vuelve a probar.
- Comprueba que `pw-record` está instalado, `ls -l /usr/bin/pw-record` (paquete de Debian
  `pipewire-bin`), y que PipeWire funciona para tu usuario: `systemctl --user status pipewire`.
- Para probar el micrófono sin AirKeys, por SSH con tu usuario: `pw-record --rate 16000 --channels 1
  /tmp/mic-test.wav`, habla, pulsa Ctrl+C, copia el archivo a tu PC para escucharlo (por ejemplo con
  `scp`) y bórralo después con `rm /tmp/mic-test.wav`.
- El medidor de nivel de la pantalla del dictado muestra el nivel después del
  [nivel automático](../README.es.md#nivel-del-micrófono) de AirKeys, que sube una voz baja hasta
  16 veces. Si aun así apenas se mueve cuando hablas, el volumen de entrada está muy bajo o
  silenciado. AirKeys nunca lo cambia; míralo en PipeWire, por ejemplo con `wpctl status` y
  `wpctl get-volume @DEFAULT_AUDIO_SOURCE@`.
- AirKeys no graba a través de ALSA (`arecord`): en el CardputerZero eso solo daba ruido en nuestras
  pruebas.

## «Voy con retraso: haz una pausa y me pongo al día»

*Voy con retraso: haz una pausa y me pongo al día* sale mientras dictas con el motor *Preciso* (el
de serie) cuando el reconocimiento va más de 2,5 segundos por detrás de tu voz. El dictado sigue:
haz una pausa corta entre frases y el reconocimiento se pone al día, y la línea desaparece. Solo si
llega a ir unos 24 segundos por detrás, AirKeys termina el dictado, como con Ctrl+Alt+V, y dice
*Iba con retraso: prueba el motor Ligero*: el micrófono se cierra, lo que ya oyó se escribe igual y
el modelo sigue cargado. No se pierde nada de lo que dijiste.

*Preciso* necesita los cuatro núcleos del procesador del CardputerZero mientras hablas, y aun con
todos va muy justo para seguir tu voz. Hablar mucho rato sin pausas hace que se retrase, y también
cualquier otra cosa que mantenga ocupado el procesador: otra app del CardputerZero, el escritorio
HDMI cuando no está en pausa, o una instalación en segundo plano.

- **Haz pausas entre frases**: con un segundo o dos le basta para ponerse al día.
- **Si se sigue retrasando, cambia a *Ligero***: Menú > Dictado por voz > **Motor de voz** →
  *Ligero*. Necesita más o menos medio núcleo, pero se equivoca más. El siguiente Ctrl+Alt+V ofrece
  descargar su modelo la primera vez (40 MB el español, 41 MB el inglés). Puedes volver a cambiar
  cuando quieras; cada motor guarda sus propios modelos.
- **O libera el procesador**: cierra otras apps del CardputerZero (`top` por SSH muestra qué lo usa)
  y deja **Pausar escritorio** en *Siempre*. (**Pausar también otras apps** libera memoria, no
  procesador: en nuestras mediciones sus servicios casi no lo usaban.)
- Hasta un segundo de retraso es normal con *Preciso*: reconoce en pasos de 1 segundo, así que las
  palabras en gris cambian más o menos una vez por segundo. Mientras va con retraso da pasos de
  hasta 2 segundos (menos procesador por segundo de voz), así que las palabras en gris pueden
  cambiar menos a menudo hasta que se pone al día.
- Lo que dijiste mientras se cargaba el modelo se escribe tarde al principio, y no cuenta como
  retraso mientras el reconocimiento lo pone al día. Si no llega a ponerse al día, la línea sale
  como mucho unos 25 segundos después de que el modelo esté listo (15 con *Ligero*).

Con *Ligero*, el retraso se ve como *Va lento: el Cardputer anda justo de memoria*: mira el
apartado siguiente.

## El dictado va lento o el texto llega tarde

- **El motor.** Con *Preciso*, una frase se escribe unos 2 segundos después de que dejas de hablar
  (como mucho unos 4 en nuestras pruebas), y las palabras en gris cambian más o menos una vez por
  segundo. *Ligero* es más rápido con una frase corta (unos 1,3 segundos), pero si la pausa entre dos
  frases es corta las junta y escribe las dos a la vez, más tarde. Si *Preciso* se retrasa, mira
  [más arriba](#voy-con-retraso-haz-una-pausa-y-me-pongo-al-día).
- **Memoria.** Con el escritorio HDMI del CardputerZero en marcha, el texto llegaba entre 7 y 11
  segundos después de hablar en nuestras primeras pruebas (con *Ligero*); con él en pausa, entre 2 y
  4 segundos. Deja **Pausar escritorio** en *Siempre* (como viene de serie), o pulsa Enter en
  *¿Pausar el escritorio HDMI?*. Con *Ligero*, *Va lento: el Cardputer anda justo de memoria*
  significa que el reconocimiento va más de 1,5 segundos por detrás; el dictado sigue, y solo se
  para a unos 24 segundos. Lo que dijiste mientras se cargaba el modelo no cuenta mientras el
  reconocimiento lo pone al día.
- *Pantalla HDMI en uso: el escritorio sigue* y *Escritorio en uso por VNC/RDP: sigue*: el
  escritorio nunca se pausa con una pantalla HDMI o un visor VNC/RDP conectado. Desconéctalo mientras
  dictas.
- *Poca RAM libre: irá más lento*: cierra otras apps del CardputerZero, o deja que el escritorio se
  pause (**Pausar escritorio** en *Siempre*, sin pantalla HDMI ni visor VNC/RDP conectado) y, con
  él, **Pausar también otras apps** (activado de serie, o Enter en la elección antes de la primera
  pausa: hasta unos 12 MB más de memoria libre en nuestras mediciones; nunca pausa nada sin el
  escritorio; si el escritorio ya está en pausa, vale desde la siguiente pausa: cierra y vuelve a
  abrir AirKeys, o pon **Pausar escritorio** en *Nunca* y otra vez como estaba). Cada modelo
  necesita su propia memoria libre: unos 140 MB con *Preciso* en español y 175 MB en inglés, y 125 y
  150 MB con *Ligero*.
- **El primer dictado** después de abrir AirKeys, o 5 minutos después del último, carga el modelo:
  unos segundos (de 3,5 a 7 con *Preciso*, de 7 a 10 con *Ligero*), más si falta memoria. Habla
  igualmente: se escribe en cuanto el modelo está listo. Con *Preciso*, ese texto se pone al día con
  tu voz poco a poco: si quieres cada frase al momento, espera a ver *Escuchando en …* antes de
  hablar.
- **Las frases largas** se escriben a unos 35-40 caracteres por segundo; mientras tanto la pantalla
  dice *Escribiendo en el PC…*.

## «Poca memoria para dictar» o «Dictado parado: poca memoria»

Antes de cargar el modelo, AirKeys comprueba que el CardputerZero tiene memoria libre suficiente,
para que nunca se cuelgue. *Poca memoria para dictar* dice cuánta hay libre, cuánta necesita el
dictado y por qué no alcanza:

| Segunda línea | Qué hacer |
| --- | --- |
| *no basta ni pausando el escritorio.* | Cierra otras apps del CardputerZero (`free -m` y `top` por SSH muestran qué usa la memoria) y vuelve a probar. |
| *no basta sin pausar el escritorio HDMI.* | **Pausar escritorio** está en *Nunca*, y pausándolo bastaría: ponlo en *Preguntar* o *Siempre* (Menú > Dictado por voz > Pausar escritorio). |
| *con HDMI conectado, el escritorio sigue.* | Desconecta la pantalla HDMI, o cierra otras apps. |
| *con VNC/RDP conectado, el escritorio sigue.* | Desconecta el visor VNC o RDP, o cierra otras apps. |
| *no basta para cargar el modelo.* | Aquí no se puede pausar el escritorio (no hay LightDM, o ya está parado): cierra otras apps. |

Una última línea *O prueba el motor Ligero en el menú.* (o *el motor Preciso*) quiere decir que el
modelo del otro motor sí cargaría con la memoria que hay ahora: Menú > Dictado por voz > **Motor de
voz**. AirKeys nunca cambia de motor por su cuenta.

Lo que necesita el dictado depende del modelo, es decir, del idioma y del **Motor de voz**: unos
140 MB con *Preciso* en español y 175 MB en inglés, y 125 y 150 MB con *Ligero*. Así que si falta
memoria:

- elige *Ligero* (Menú > Dictado por voz > Motor de voz), que necesita menos;
- deja **Pausar también otras apps** activado (de serie, y Enter en la elección antes de la primera
  pausa), que libera hasta unos 12 MB más cuando el escritorio se pausa (el *Libera ~45 MB* de la
  pantalla solo cuenta el escritorio). Si elegiste solo el escritorio (D), actívalo en el menú: una
  pausa en marcha nunca se rehace, así que vale desde la siguiente pausa; cierra y vuelve a abrir
  AirKeys, o pon **Pausar escritorio** en *Nunca* y otra vez como estaba, antes de dictar.
- para ver por qué no cargó, o por qué va lento: el log de la app (mira [Logs](#logs)) tiene una
  línea *voice: memory guard: … MB available, zram … MB free, …, need … MB …: ok|tight|refuse* cada
  vez que decide si cargar un modelo, y *voice: model ready: load … s, rss … MB, peak … MB, …* en
  cuanto ha cargado, con la memoria libre al empezar a cargar.

*Dictado parado: poca memoria* significa que faltó memoria con el modelo cargado: la swap de la
tarjeta SD empezó a llenarse, el sistema se atascó por falta de memoria o quedaron menos de 24 MB
libres; entonces AirKeys saca el modelo de la memoria al momento (un escritorio en pausa sigue así
hasta que cierras AirKeys). También sale cuando el escritorio volvió con un modelo que no se habría
cargado junto a él: entonces el dictado termina como con Ctrl+Alt+V, lo que ya oyó se escribe igual,
y solo después el modelo sale de la memoria (al momento si aún se estaba cargando). Con *Ligero*
también significa que el reconocimiento se quedó unos 24 segundos por detrás: entonces el dictado
termina igual, y el modelo sigue cargado.
*El reconocedor se cerró (¿memoria?).* significa que algo paró el proceso de voz desde fuera, casi
siempre el sistema, porque se quedó sin memoria, o que no cerró el micrófono a tiempo al
final de un dictado (2 segundos, más si el proceso de voz ya iba lento, hasta unos 10) y AirKeys
lo paró (lo que aún no había escrito se pierde); los [logs](#logs) dicen cómo terminó.

## «El reconocedor falló: ver Solución de problemas»

El proceso de voz no pudo arrancar, o terminó con un error. Lo que aún no había escrito se pierde; el
teclado y el ratón siguen funcionando. Pulsa Ctrl+Alt+V para probar otra vez. Si vuelve a fallar:

1. Cierra AirKeys (Ctrl+Alt+Q) y vuelve a abrirla.
2. En el menú del dictado, borra el modelo y descárgalo otra vez, o elige el otro **Motor de voz**.
3. Instala AirKeys Zero otra vez desde la Store. Solo carga sus bibliotecas de voz si nadie más puede
   cambiarlas, así que rechaza una copia con otros permisos.

El motivo está en el [log](#logs) de AirKeys, en la línea `voice: the worker exited (…)`. Si nada de
esto lo arregla, [abre una incidencia](https://github.com/nikeon6/airkeys-zero/issues) con esa línea.

## El dictado se equivoca de palabras

- Comprueba **Dictado** (Menú > Dictado por voz): es el idioma en el que hablas, y no sigue al
  idioma de la pantalla.
- Comprueba **Motor de voz** en el menú del dictado: en nuestra prueba en español, *Preciso* (el de
  serie) acertó un 95 % de las palabras y *Ligero* entre el 85 y el 90 %. Si usas *Ligero*, prueba
  *Preciso*.
- Los modelos son lo bastante pequeños para funcionar en el CardputerZero. Los fallos típicos son las
  palabras cortas, los nombres y las palabras de otros idiomas. Habla a ritmo normal, cerca del
  CardputerZero, con poco ruido alrededor, y haz pausas entre frases. No hace falta alzar la voz:
  AirKeys ajusta él solo el nivel del micrófono
  ([Nivel del micrófono](../README.es.md#nivel-del-micrófono)).
- *Cardputer*, *AirKeys* y *M5Stack* se corrigen cuando el reconocedor los escribe mal de las
  formas habituales, en la pantalla y en lo que se escribe
  ([Nombres de productos](../README.es.md#nombres-de-productos)). Solo funciona con palabras enteras.
  En inglés, *air kiss* también se escribe como `AirKeys`.
- La puntuación que pone *Preciso* por su cuenta se quita a propósito: di la puntuación que quieras
  (*coma*, *punto*…), igual que con *Ligero*.
- Los números salen en letra (*veintitrés*, *twenty three*).
- Que una orden se escriba como palabras es a propósito: las órdenes que pulsan Enter solo cuentan
  al final de una frase, las de edición solo solas, una orden justo después de *el*, *la*, *un*, *a*,
  *en*… (*the*, *a*…) o antes de *de* / *of* es una palabra, y, con *Ligero*, si el reconocedor no
  está seguro de todas las palabras de una de esas órdenes, escribe las palabras. Mira
  [Órdenes habladas](../README.es.md#órdenes-habladas).
- Con *Ligero*, una frase de una sola palabra de la que el reconocedor no está seguro (suele ser un
  clic o un ruido) no se escribe.
- *Preciso* no dice cuán seguro está de cada palabra: con él una palabra sola siempre se escribe, y
  una orden donde está permitida siempre cuenta. Di las órdenes a propósito, y usa *borra eso* si
  una se oyó mal.
- *Borra eso*, dicho solo y antes de 30 segundos, borra la última frase.

## Las tildes, la ñ, ¿ o ¡ dictadas salen mal

- La **Distribución del PC** de AirKeys (Menú > Teclado del PC) tiene que coincidir con la del PC.
  Con *Inglés (EE. UU.)*, el dictado en español no escribe tildes a propósito (`á` → `a`, `ñ` → `n`,
  sin `¿` `¡`), y la pantalla del dictado lo avisa: pon el PC y AirKeys en *Español (España)* para
  tenerlas.
- La distribución de español de Latinoamérica no está soportada: las letras con tilde salen como
  otros caracteres. Añade la distribución *Español (España)* en el PC y úsala mientras dictas.
- En Linux, la distribución del PC tiene que ser *Español* o *Español (Windows)*: con *Español (sin
  teclas muertas)*, `á` sale como `´a`.
- Las mayúsculas tienen en cuenta el Bloq Mayús del PC, tal como lo indica el PC.

## Decir «nueva línea» envió mi mensaje del chat

*Nueva línea*, *salto de línea*, *nuevo párrafo*, *punto y aparte*, *new line* y *new paragraph*
pulsan **Enter**, y en las apps de chat (y en muchos cuadros de mensaje) Enter envía el mensaje; en
un terminal ejecuta la orden. Solo cuentan como últimas palabras de una frase, así que una frase que
simplemente las contiene se escribe como palabras. Si no quieres pulsar Enter con la voz, no termines
una frase con ellas, o quita las **Órdenes habladas** en el menú del dictado (entonces no funciona
ninguna orden y cada palabra se escribe tal cual).

## «Nada que borrar: tecleaste después»

*Borra eso* solo borra la última frase del dictado actual, y solo si se terminó de escribir hace
menos de 30 segundos y después no se escribió ni pulsó nada a través de AirKeys (otra orden de
edición, una tecla, un clic o una frase que se cortó). AirKeys nunca envía Retrocesos a ciegas.
Bórrala a mano, o con *borra palabra*.

## El PC se desconectó mientras dictaba

- *En pausa: PC desconectado*: el micrófono está cerrado. *Sin escribir: «…»* muestra lo que no llegó
  al PC. **Enter** vuelve a conectar, lo escribe (si tiene menos de 60 segundos) y vuelve a escuchar;
  **Esc** termina el dictado.
- *Se cortó: revisa el PC*: una frase se quedó a medias. Mira qué llegó; AirKeys no la vuelve a
  escribir, para que nunca salga dos veces.
- *Teclas sin enviar: se cortó la escritura*: las teclas que pulsaste mientras una frase iba de camino
  la estaban esperando, y se descartaron cuando su escritura se cortó (para que no acaben donde no
  deben). Vuelve a pulsarlas.
- *Escritura detenida*: pulsaste Esc mientras se escribía una frase.

## El dictado se para solo

| Mensaje | Por qué |
| --- | --- |
| *Dictado parado: no se oía nada* | 15 segundos sin palabras nuevas (los 5 últimos se cuentan en pantalla). |
| *Dictado parado: límite de 3 min* | Un dictado dura como mucho 3 minutos (los 10 últimos segundos se cuentan), para que el ruido o una tele nunca dejen el micrófono abierto. Vuelve a empezar para seguir. |
| *Dictado parado: poca memoria* | Mira [más arriba](#poca-memoria-para-dictar-o-dictado-parado-poca-memoria). |
| *Iba con retraso: prueba el motor Ligero* | El reconocimiento con *Preciso* se quedó unos 24 segundos por detrás de tu voz: mira [más arriba](#voy-con-retraso-haz-una-pausa-y-me-pongo-al-día). |
| *HDMI conectado: dictado parado* | Se conectó una pantalla HDMI con el escritorio en pausa: el dictado termina (lo que oyó se escribe), el modelo sale de la memoria y el escritorio vuelve. |
| *No se pudo conectar con …* | Mira [Ctrl+Alt+V no dicta](#ctrlaltv-no-dicta). |

## «No se pudo pausar el escritorio»

AirKeys intentó pausar el escritorio HDMI y no pudo. Si la memoria basta sin la pausa, el dictado
sigue (más lento); si no, no empieza. Si la propia pausa falló o tardó demasiado (el escritorio
puede estar aún parándose, y volverá a arrancar), esta vez el dictado no empieza, para que el modelo
nunca se cargue mientras el escritorio arranca de nuevo; el siguiente Ctrl+Alt+V espera a que vuelva
(*Esperando al escritorio…*, hasta 15 segundos) y dicta sin la pausa si la memoria basta. El primer
dictado justo después de abrir AirKeys espera igual si la pausa anterior aún está terminando (si lo
vuelves a abrir nada más cerrarlo, o tras una actualización), y también si LightDM simplemente está
parado (a mano, o porque falló), que AirKeys no puede distinguir; con **Pausar escritorio** en
*Nunca* no espera. Los motivos habituales:

- hay una pantalla HDMI, o un visor VNC o RDP, conectado al escritorio del CardputerZero;
- el sistema no usa LightDM, o el escritorio ya está parado o en pausa;
- LightDM no se paró en 20 segundos (vuelve a arrancar; `journalctl -u lightdm` dice por qué);
- sudo pide contraseña y fue incorrecta tres veces (*Contraseña incorrecta*), o tu usuario no puede
  usar sudo;
- faltan `/usr/bin/sudo` o `/usr/bin/airkeys-zero-desktop`: reinstala AirKeys Zero.

Con **Pausar también otras apps** activado, AirKeys espera hasta 55 segundos a la pausa (30 sin
ella). Si uno de esos servicios no se para, la pausa no falla por eso: ese servicio sigue en marcha,
y AirKeys anota en su log lo que dijo systemctl (mira [Logs](#logs)).

`airkeys-zero-desktop status` (sin sudo) dice lo que ve el ayudante: `available` (se puede pausar),
`paused` (en pausa), `hdmi`, `inactive` (no hay un escritorio LightDM en marcha) o `unsupported` (no
se puede aquí). El log de la propia pausa: `journalctl -u airkeys-zero-desktop-pause`.

## El escritorio HDMI no ha vuelto

Sigue en pausa mientras AirKeys está abierto, desde tu primer dictado, sin límite de tiempo, y
vuelve solo cuando cierras AirKeys, pones **Pausar escritorio** en *Nunca* (Menú > Dictado por voz),
conectas una pantalla HDMI o si AirKeys deja de responder durante unos 5 minutos (AirKeys le dice a
la pausa que sigue ahí cada 30 segundos). Mientras está en pausa, la opción **Pausar escritorio**
del menú dice *En pausa ahora · vuelve al salir de AirKeys*. Para que vuelva ya:

```sh
sudo airkeys-zero-desktop resume       # termina la pausa de AirKeys (y vuelven las otras apps)
sudo systemctl start lightdm           # si LightDM sigue parado
```

Reiniciar el CardputerZero siempre lo trae de vuelta: la pausa no cambia nada en el disco.

## RaspyJack, Desk Mode, caddy o lldpd no han vuelto

Con **Pausar también otras apps** activado, AirKeys pausa esos servicios junto con el escritorio
HDMI, y vuelven solos con él (*Escritorio HDMI y otras apps de vuelta*): systemd vuelve a arrancar
exactamente los que estaban en marcha cuando empezó la pausa, en orden inverso, y lo intenta una vez
más si alguno no arranca. Los que no estaban en marcha nunca se tocan, ni tampoco uno que necesiten
otros servicios en marcha (pararlo los pararía también, y no volverían): ese sigue en marcha, y el
log de AirKeys dice *left running: other running services need it*.

Si alguno sigue parado después de que haya vuelto el escritorio:

```sh
systemctl status raspyjack-device      # o raspyjack-webui, caddy, cz-desk-mode, lldpd
journalctl -u raspyjack-device -n 50   # por qué no arrancó
sudo systemctl start raspyjack-device  # arrancarlo a mano
```

Al reiniciar el CardputerZero también arrancan como siempre: nunca se desactivan. Si los necesitas en
marcha mientras dictas, desactiva **Pausar también otras apps** (Menú > Dictado por voz). Si ahora
están en pausa, eso vale desde la siguiente pausa: para tenerlos ya, pon **Pausar escritorio** en
*Nunca* (y otra vez en *Siempre* si quieres volver a pausar el escritorio), o cierra AirKeys. Una tarea
que RaspyJack estuviera haciendo en segundo plano se para con su servicio, como con cualquier parada
de ese servicio.

## Se cerraron las apps del escritorio HDMI

Es lo que hace la pausa: para LightDM y la sesión de escritorio que abrió, con todas las apps
abiertas en ella (se cierran, no se congelan). AirKeys lo dijo en la elección que sale una vez antes
de la primera pausa, y avisa en cada pausa. Si usas apps en ese escritorio, pon **Pausar
escritorio** en *Preguntar* (solo pregunta cuando falta memoria) o en *Nunca* (Menú > Dictado por
voz > Pausar escritorio). Los servicios en segundo plano que añade **Pausar también otras apps**
(activado de serie, o según elegiste antes de la primera pausa) solo se paran mientras dura la
pausa: mira [más arriba](#raspyjack-desk-mode-caddy-o-lldpd-no-han-vuelto).

## Logs

```sh
journalctl -u airkeys-zero -n 100 --no-pager                                  # servicio Bluetooth
journalctl --user -u APPLaunch.service -n 200 --no-pager | grep -i -A5 airkeys   # app de pantalla
journalctl --user -u APPLaunch.service -n 300 --no-pager | grep 'update:'      # búsquedas y actualizaciones
journalctl -u airkeys-zero-coex -n 50 --no-pager                              # coexistencia WiFi/BT
journalctl --user -u APPLaunch.service -n 300 --no-pager | grep 'voice:'       # dictado por voz
journalctl --user -u APPLaunch.service -n 300 --no-pager | grep 'desktop:'     # pausa del escritorio (app)
journalctl -u airkeys-zero-desktop-pause -n 30 --no-pager                     # pausa del escritorio HDMI
```

Gh0st OS no guarda logs hasta que los activas en su app Settings (**Privacy → Logs**).

Las líneas del dictado por voz dicen qué falló (códigos de error y, si se para, los mensajes del
propio motor de voz) y cifras de la memoria y del modelo (el veredicto de la comprobación de
memoria, lo que tardó en cargar el modelo y cuánto ocupa, el final de cada dictado), nunca lo que
dijiste.
