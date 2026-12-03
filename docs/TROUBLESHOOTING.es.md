# Solución de problemas

[Read in English](TROUBLESHOOTING.md)

## El PC no encuentra «AirKeys Zero»

- Si AirKeys dice *Falta el ajuste de Bluetooth*, hazlo antes (mira más abajo).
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
- Comprueba que el servicio funciona: `systemctl status airkeys-zero` en el dispositivo. La app muestra
  *Servicio Bluetooth parado* en rojo cuando no puede comunicarse con él, o cuando el propio Bluetooth
  no está en marcha (`systemctl status bluetooth`; AirKeys se vuelve a preparar sola cuando vuelve).

## Estaba emparejado pero ya no conecta

- Pulsa cualquier tecla en AirKeys Zero: avisa al último PC automáticamente, como un teclado Bluetooth
  de verdad.
- Si el PC muestra AirKeys Zero como emparejado pero nunca como conectado, quita **AirKeys Zero** de
  los dispositivos Bluetooth del PC, elige **Olvidar este PC** en el menú de AirKeys y vuelve a
  emparejar. (*Olvidar este PC* solo hace que el PC borre también el emparejamiento si está conectado
  en ese momento.)
- Si reinstalaste la imagen del CardputerZero, el PC aún guarda la clave antigua: quita primero el
  dispositivo en el PC.
- En Linux, mira también [Linux empareja pero no escribe o no se reconecta](#linux-empareja-pero-no-escribe-o-no-se-reconecta).

## Volver a emparejar un PC falla sin ningún mensaje

Cuando AirKeys ya conoce un PC y ese PC ha perdido su parte del emparejamiento (quitaste AirKeys Zero
de su configuración Bluetooth, reinstalaste su sistema o arrancaste el otro sistema de un PC con
arranque dual), volver a emparejarlo puede fallar sin ningún mensaje en AirKeys, o el PC solo dice que
no se pudo emparejar. El CardputerZero aún guarda el emparejamiento antiguo de esa dirección Bluetooth
y rechaza uno nuevo.

1. En el menú de AirKeys elige **Olvidar este PC**. Actúa sobre el PC conectado o, si no hay ninguno
   conectado, sobre el último. (Con varios PC, la línea de abajo de la opción **Sistema del PC** dice
   cuál es: *Se aplica a: …*.)
2. Quita también **AirKeys Zero** de la configuración Bluetooth del PC, si sigue apareciendo.
3. Vuelve a elegir **Emparejar un PC nuevo**.

Si ese PC no es el último que usó AirKeys, quítalo a mano en el CardputerZero:
`sudo bluetoothctl devices` muestra los dispositivos emparejados con sus nombres y después
`sudo bluetoothctl remove <dirección>` lo borra.

## Emparejar un segundo PC

AirKeys recuerda varios PC pero escribe en uno cada vez. Al elegir **Emparejar un PC nuevo** se
desconecta el actual y el nuevo pasa a ser el activo; si cancelas el emparejamiento (Esc), se
reconecta el PC anterior. Para cambiar a otro PC ya emparejado, elige **Desconectar** en el menú de
AirKeys (o apaga el Bluetooth del PC actual) y luego pulsa **Conectar** sobre AirKeys Zero en la
configuración Bluetooth del otro PC. Mientras haya un PC conectado, los demás se rechazan.

## Linux empareja pero no escribe o no se reconecta

- El PC tiene que confiar en AirKeys Zero o puede rechazarlo cuando se reconecta. GNOME y KDE lo hacen
  al emparejar desde su configuración; en `bluetoothctl` ejecuta `trust <dirección>` y en Blueman
  elige *Confiar*.
- El servicio Bluetooth del PC necesita su plugin `input`, que las distribuciones de escritorio traen
  activado. En el PC, `journalctl -b -u bluetooth` muestra por qué se rechazó la conexión del teclado.
- Si no, elige **Olvidar este PC** en AirKeys, quita AirKeys Zero en el PC y vuelve a emparejar.

## `~`, `€` u otros símbolos salen mal en Linux

- En el menú de AirKeys, **Sistema del PC** tiene que decir **Linux** para este PC (los PC
  emparejados antes de AirKeys 0.2.0 cuentan como Windows) y la **Distribución del PC** tiene que
  coincidir con la del PC.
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

Abre el menú, selecciona **Sistema del PC** y pulsa ← o → (o Enter) para cambiar entre Windows y
Linux. Cambia el PC conectado o, si no hay ninguno, el último; con varios PC la línea de abajo dice
cuál (*Se aplica a: …*). Si no hay ningún PC emparejado, dice *Primero empareja un PC*. En modo
teclado la pantalla principal muestra el sistema.

## Arranque dual (Windows y Linux en el mismo PC)

Los dos sistemas usan la misma dirección Bluetooth del PC, pero cada uno guarda su propio
emparejamiento, así que AirKeys solo puede estar emparejado con uno de ellos a la vez. Antes de
cambiar, elige **Olvidar este PC** con el sistema actual conectado (también borra su emparejamiento);
luego arranca el otro sistema y elige **Emparejar un PC nuevo** con ese sistema. Si ya cambiaste sin
olvidarlo, mira [Volver a emparejar un PC falla sin ningún mensaje](#volver-a-emparejar-un-pc-falla-sin-ningún-mensaje)
(y, más adelante, quita AirKeys Zero de la configuración Bluetooth del primer sistema antes de volver
a emparejarlo).

## Los símbolos salen mal (p. ej. `@` escribe `"`)

AirKeys tiene que saber qué distribución de teclado usa el PC. En el menú de AirKeys pon
**Distribución del PC** en **Español (España)** o **Inglés (EE. UU.)** según la del PC, y comprueba
que el **Sistema del PC** (Windows o Linux) es el correcto para ese PC. Las letras y los números
funcionan con cualquier distribución; solo dependen de ella los símbolos de la capa Sym. En Linux,
mira también el apartado de `~` y `€` de más arriba.

## El ratón aéreo deriva o va al revés

- Deja el CardputerZero quieto un segundo y pulsa **R** en modo ratón para recalibrar el giroscopio.
  AirKeys también corrige solo la deriva lenta cuando el dispositivo está quieto.
- Usa **Invertir ejes** en el menú si arriba/abajo o izquierda/derecha van al revés según cómo lo
  sujetes.
- **Sensibilidad** (1-10) cambia la velocidad; la velocidad del puntero del PC también influye.

## La pantalla se apaga

Es a propósito: tras el tiempo de inactividad del launcher (30 s por defecto) AirKeys apaga la
pantalla para ahorrar batería. El teclado y el ratón siguen funcionando y cualquier tecla la enciende.

## Se quedan teclas pulsadas en el PC

No debería pasar nunca (AirKeys suelta todo al cambiar de pantalla, salir o perder la conexión). Si
pasa, pulsa y suelta esa tecla otra vez y, por favor,
[abre un issue](https://github.com/nikeon6/airkeys-zero/issues) con los logs de abajo.

## AirKeys dice «Falta el ajuste de Bluetooth»

Los PC no pueden conectarse a AirKeys hasta hacer el ajuste de Bluetooth (una sola vez): abre el
menú, elige **Ajuste de Bluetooth** y pulsa Enter. En un CardputerZero de serie no hace falta
contraseña. Si tu usuario la necesita para sudo, AirKeys te pide la de tu usuario del CardputerZero
(la que pide `sudo`); se le pasa directamente a `sudo` y nunca se muestra ni se guarda. Si tu
usuario no puede usar sudo, un administrador puede ejecutar `sudo airkeys-zero-bluetooth enable`.
AirKeys te lo propone cada vez que se abre hasta que esté hecho. Si usabas AirKeys 0.1.0, te lo
volverá a pedir tras actualizar: la 0.1.0 hacía este cambio sola y las versiones nuevas preguntan
antes.

Mientras tanto, el servicio de AirKeys sigue en marcha y espera al ajuste. (Con la 0.1.1 se cerraba
y se reiniciaba cada pocos segundos, y la app podía decir *Servicio Bluetooth parado*: el ajuste
también lo arregla.) Justo después del ajuste, la línea de estado dice *Preparando el Bluetooth…*
unos segundos mientras el Bluetooth se reinicia.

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

## AirKeys no conecta tras una actualización («El chip Bluetooth no responde»)

Dos veces en un CardputerZero, justo cuando una actualización reiniciaba el servicio de AirKeys, el
propio chip Bluetooth dejó de responder. El Bluetooth y AirKeys siguen en marcha, pero nada llega al
PC, pulsar teclas no reconecta y solo reiniciar el chip (o el CardputerZero) lo arregla.

**Lo que hace AirKeys sola.** El servicio de AirKeys le pregunta al chip su versión unos segundos
después de que el Bluetooth esté listo, y otra vez cuando una reconexión o una llamada al Bluetooth
no recibe respuesta a tiempo. Si el chip no contesta dos veces seguidas (3 segundos cada una),
AirKeys lo da por bloqueado:

- Si la app de AirKeys está abierta, reinicia el chip ella sola: la línea de estado dice
  *Reiniciando el chip Bluetooth…* y después *Chip Bluetooth reiniciado*, y AirKeys vuelve a conectar
  con el último PC. Lo hace como mucho dos veces por hora, con sudo sin contraseña (nunca muestra la
  pantalla de contraseña para esto), y solo desde la pantalla principal o el menú. Reiniciar el chip
  corta todas las conexiones Bluetooth del CardputerZero (auriculares, un móvil que lo usa de
  altavoz), que en ese momento tampoco funcionan.
- Tras una actualización instalada desde la app Store o con `apt`, el paquete también comprueba el
  chip 45 segundos después de reiniciar el servicio de AirKeys, como root, y lo reinicia solo si no
  contesta dos veces. Eso funciona aunque AirKeys esté cerrada.

**Cuándo te pregunta.** Si sudo necesita contraseña, si el chip se bloquea por tercera vez en una
hora o si un reinicio falló, la línea de estado dice *El chip Bluetooth no responde* en rojo, con
*Enter: reiniciar el chip* debajo. Pulsa Enter (o elige **Reiniciar chip Bluetooth** arriba del
menú); AirKeys te pide la contraseña solo si sudo la necesita. Reiniciarlo tarda hasta 20 segundos.

**«Reinicia el CardputerZero.»** AirKeys lo dice cuando reiniciar el chip ha fallado dos veces,
cuando un reinicio fallido ha dejado el Bluetooth sin adaptador, o cuando el chip Bluetooth no es uno
que pueda reiniciar (solo puede con un chip en un puerto serie, como el del propio CardputerZero).
Reiniciar el CardputerZero siempre lo arregla.

A mano, por SSH: `sudo airkeys-zero-bluetooth reset-controller`. Para ver qué pasó:
`journalctl -u airkeys-zero | grep -i controller` (las comprobaciones del servicio),
`journalctl -u airkeys-zero-btcheck` (la comprobación tras una actualización) y
`journalctl --user -u APPLaunch.service | grep 'bluetooth chip'` (los reinicios de la app, con su hora
y resultado).

## AirKeys dice «Otro ajuste del Bluetooth lo anula»

Otro ajuste de `bluetooth.service` en el CardputerZero (un archivo de systemd, por ejemplo creado
con `systemctl edit bluetooth`) decide cómo arranca `bluetoothd`, así que el ajuste de AirKeys no
tiene efecto. Ejecuta `systemctl cat bluetooth` para ver qué archivo es. Después bórralo o añade
`--noplugin=input` a su línea `ExecStart=`, y repite el ajuste de Bluetooth. Si el mensaje sale al
restaurar el Bluetooth normal, es ese archivo el que mantiene apagado el plugin de entrada: quítale
`--noplugin=input` (o borra el archivo) y reinicia el Bluetooth.

## Mi teclado o mando Bluetooth ya no se conecta al CardputerZero

Con el ajuste de Bluetooth aplicado, `bluetoothd` arranca sin su plugin `input` (si no, ocuparía los
canales que necesita un teclado Bluetooth), así que los dispositivos de entrada Bluetooth *clásicos*
no pueden conectarse **al** CardputerZero; los BLE sí. Para recuperarlo: en el menú de AirKeys elige
**Ajuste de Bluetooth** y pulsa Enter, ejecuta `sudo airkeys-zero-bluetooth disable` o desinstala
AirKeys Zero.

## El PC muestra el CardputerZero como altavoz

Es el audio Bluetooth (A2DP) del propio CardputerZero, no AirKeys. Si el PC cambia el sonido a él,
vuelve a elegir tu salida habitual: en Windows en el icono del altavoz de la barra de tareas y en
Linux en la configuración de sonido.

## No aparece el aviso de actualización

- La búsqueda solo se hace mientras AirKeys está abierta, como mucho una vez al día (una hora después
  si un intento falla), y solo si **Buscar actualizaciones** dice *Auto*. Espera mientras estás en
  modo ratón, en las pantallas de emparejar, de ajuste o de actualización, o mientras el CardputerZero
  no tiene conexión de red.
- El aviso sale una vez por versión, en la pantalla principal o en el menú y con la pantalla
  encendida. Después siguen la marca verde **↑ X** de la cabecera y la opción **Actualizar a X** del
  menú.
- Para buscar en el momento, pulsa Enter sobre **Buscar actualizaciones**.
- Una versión nueva que la Store aún está revisando solo se ofrece cuando se aprueba.
- AirKeys no vuelve a ofrecer una versión cuya descarga no superó las comprobaciones: actualiza desde
  la app Store. Desde entonces esa versión aparece como **AirKeys X está en la Store**.
- Un **AirKeys X está en la Store** amarillo al principio del menú (y el aviso único *AirKeys X: usa
  la app Store*) significa que la Store tiene una versión más reciente que AirKeys no
  puede instalar por sí misma: actualízala desde la app Store (mira *Buscar actualizaciones* más
  abajo).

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
| *Falló la instalación.* | `apt-get` no pudo instalar el paquete (por ejemplo, falta una dependencia, no hay espacio libre o habría tenido que desinstalar otro paquete, algo que AirKeys nunca le deja hacer). | Mira los logs de abajo. Actualiza desde la app Store o, por SSH, ejecuta `sudo dpkg --configure -a` y `sudo apt-get -f install`. |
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
- O descarga `airkeys-zero_X_all.deb` de la
  [página de versiones](https://github.com/nikeon6/airkeys-zero/releases) y ejecuta
  `sudo apt install ./airkeys-zero_X_all.deb` en el CardputerZero.

## Logs

```sh
journalctl -u airkeys-zero -n 100 --no-pager                                  # servicio Bluetooth
journalctl --user -u APPLaunch.service -n 200 --no-pager | grep -i -A5 airkeys   # app de pantalla
journalctl --user -u APPLaunch.service -n 300 --no-pager | grep 'update:'      # búsquedas y actualizaciones
```
