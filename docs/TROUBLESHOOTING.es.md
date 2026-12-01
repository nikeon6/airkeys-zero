# Solución de problemas

[Read in English](TROUBLESHOOTING.md)

## Windows no encuentra «AirKeys Zero»

- Si AirKeys dice *Falta el ajuste de Bluetooth*, hazlo antes (mira más abajo).
- Abre AirKeys Zero, pulsa **Ctrl+Alt+Esc** y elige **Emparejar un PC nuevo**. El CardputerZero solo
  es visible mientras esa pantalla muestra la cuenta atrás (3 minutos).
- En Windows usa **Configuración → Bluetooth y dispositivos → Agregar dispositivo → Bluetooth** (no
  «Todo lo demás») y acerca el CardputerZero al PC.
- Comprueba que el servicio funciona: `systemctl status airkeys-zero` en el dispositivo. La app muestra
  *Servicio Bluetooth parado* en rojo cuando no puede comunicarse con él.

## Estaba emparejado pero ya no conecta

- Pulsa cualquier tecla en AirKeys Zero: avisa al último PC automáticamente, como un teclado Bluetooth
  de verdad.
- Si Windows muestra «Emparejado» pero nunca «Conectado», quita **AirKeys Zero** de los dispositivos
  Bluetooth de Windows, elige **Olvidar este PC** en el menú de AirKeys y vuelve a emparejar.
  (*Olvidar este PC* solo hace que el PC borre también el emparejamiento si está conectado en ese
  momento.)
- Si reinstalaste la imagen del CardputerZero, Windows aún guarda la clave antigua: quita primero el
  dispositivo en Windows.

## Emparejar un segundo PC

AirKeys recuerda varios PCs pero escribe en uno cada vez. Al elegir **Emparejar un PC nuevo** se
desconecta el actual y el nuevo pasa a ser el activo; si cancelas el emparejamiento (Esc), se
reconecta el PC anterior. Para cambiar a otro PC ya emparejado, elige **Desconectar** en el menú de
AirKeys (o apaga el Bluetooth del PC actual) y luego pulsa **Conectar** sobre AirKeys Zero en la
configuración Bluetooth del otro PC. Mientras haya un PC conectado, los demás se rechazan.

## Los símbolos salen mal (p. ej. `@` escribe `"`)

AirKeys tiene que saber qué distribución de teclado usa Windows. En el menú de AirKeys pon
**Distribución del PC** en **Español (España)** o **Inglés (EE. UU.)** según la de Windows. Las letras
y los números funcionan con cualquier distribución; solo dependen de ella los símbolos de la capa Sym.

## El ratón aéreo deriva o va al revés

- Deja el CardputerZero quieto un segundo y pulsa **R** en modo ratón para recalibrar el giroscopio.
  AirKeys también corrige solo la deriva lenta cuando el dispositivo está quieto.
- Usa **Invertir ejes** en el menú si arriba/abajo o izquierda/derecha van al revés según cómo lo
  sujetes.
- **Sensibilidad** (1-10) cambia la velocidad; la velocidad del puntero de Windows también influye.

## La pantalla se apaga

Es a propósito: tras el tiempo de inactividad del launcher (30 s por defecto) AirKeys apaga la
pantalla para ahorrar batería. El teclado y el ratón siguen funcionando y cualquier tecla la enciende.

## Se quedan teclas pulsadas en el PC

No debería pasar nunca (AirKeys suelta todo al cambiar de pantalla, salir o perder la conexión). Si
pasa, pulsa y suelta esa tecla otra vez y, por favor,
[abre un issue](https://github.com/nikeon6/airkeys-zero/issues) con los logs de abajo.

## AirKeys dice «Falta el ajuste de Bluetooth»

Los PC no pueden conectarse a AirKeys hasta hacer el ajuste de Bluetooth (una sola vez): abre el menú,
elige **Ajuste de Bluetooth** y pulsa Enter. Te pide la contraseña de tu usuario del CardputerZero (la
que pide `sudo`); se le pasa directamente a `sudo` y nunca se muestra ni se guarda. Si tu usuario no
puede usar sudo, un administrador puede ejecutar `sudo airkeys-zero-bluetooth enable`. AirKeys te lo
propone cada vez que se abre hasta que esté hecho. Si usabas AirKeys 0.1.0, te lo volverá a pedir
tras actualizar: la 0.1.0 hacía este cambio sola y las versiones nuevas preguntan antes.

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

## Windows muestra el CardputerZero como altavoz

Es el audio Bluetooth (A2DP) del propio CardputerZero, no AirKeys. Si Windows cambia el sonido a él,
elige tu salida habitual en el icono del altavoz de la barra de tareas.

## Logs

```sh
journalctl -u airkeys-zero -n 100 --no-pager                                  # servicio Bluetooth
journalctl --user -u APPLaunch.service -n 200 --no-pager | grep -i -A5 airkeys   # app de pantalla
```
