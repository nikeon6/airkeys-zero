# Solución de problemas

[Read in English](TROUBLESHOOTING.md)

## Windows no encuentra «AirKeys Zero»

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

## Mi teclado o mando Bluetooth ya no se conecta al CardputerZero

Mientras AirKeys Zero está instalado, `bluetoothd` arranca sin su plugin `input` (si no, ocuparía los
canales que necesita un teclado Bluetooth). Los dispositivos de entrada Bluetooth *clásicos* no pueden
conectarse **al** CardputerZero; los BLE sí. Desinstala AirKeys Zero para recuperarlo.

## Windows muestra el CardputerZero como altavoz

Es el audio Bluetooth (A2DP) del propio CardputerZero, no AirKeys. Si Windows cambia el sonido a él,
elige tu salida habitual en el icono del altavoz de la barra de tareas.

## Logs

```sh
journalctl -u airkeys-zero -n 100 --no-pager                                  # servicio Bluetooth
journalctl --user -u APPLaunch.service -n 200 --no-pager | grep -i -A5 airkeys   # app de pantalla
```
