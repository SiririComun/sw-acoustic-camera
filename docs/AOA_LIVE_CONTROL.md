# Control continuo de la cámara acústica

`tools/aoa_live.py` es un interruptor de observación para LaZ2. No tiene
duración máxima ni genera archivos de medición. Una sola sesión es dueña del
bitstream, C920, HDMI, PCM DMA, tracker PL y buzzer. La interfaz `status`/`off`
funciona desde otra terminal de la placa.

Usar como root con el Python de PYNQ y un par BIT/HWH AOA3 correspondiente:

```bash
sudo /usr/local/share/pynq-venv/bin/python3 tools/aoa_live.py on \
  --bit /home/xilinx/aoa3/base.bit --buzzer off --frequency-hz 2540

sudo /usr/local/share/pynq-venv/bin/python3 tools/aoa_live.py status
sudo /usr/local/share/pynq-venv/bin/python3 tools/aoa_live.py off
```

La modalidad automática acepta el rango completo soportado por el tracker
(1–3 kHz) o uno más estrecho. El detector elige **un tono estable a la vez**
con consenso entre al menos tres canales. Cuando aparece un tono nuevo,
configura el PL; cuando desaparece, lo deshabilita y oculta los marcadores.
La adquisición inicial reinicia brevemente los resultados del PL.
En modo pulsado, la adquisición acepta un solo intervalo con consenso y
mantiene la última frecuencia entre pulsos; así el tracker sigue listo para el
siguiente pulso. La primera detección puede ocurrir después del primer pulso.
Con `--auto-frequency`, `--frequency-refresh-seconds` revisa las estimaciones
recientes cada intervalo indicado (2 s por defecto; rango 0,25–3600 s). Solo
ajusta la referencia PDoA del PL si al menos tres micrófonos concuerdan en
varias ventanas recientes, la frecuencia es estable y difiere en el décimo
de hercio mostrado respecto a la actual. Durante ese ajuste PDoA se pausa
por dos ventanas I/Q;
TDoA permanece activo y conserva su estado.
`status` muestra `frequency_checks`, `frequency_candidate_hz` y
`frequency_retunes`. La pantalla separa `Audio` (frecuencia medida en la
última revisión; `sin tono` si no hay consenso reciente) de `PL` (frecuencia
configurada). `frequency_checks` sigue aumentando incluso cuando no se
detecta un tono. La misma frecuencia puede aparecer en revisiones sucesivas
sin escribir registros idénticos en el PL.

```bash
sudo /usr/local/share/pynq-venv/bin/python3 tools/aoa_live.py on \
  --bit /home/xilinx/aoa3/base.bit --buzzer pulsed \
  --auto-frequency --band 2200 2800
```

Por ejemplo, para revisar cada 5 s con tono sostenido:

```bash
sudo /usr/local/share/pynq-venv/bin/python3 tools/aoa_live.py on \
  --bit /home/xilinx/aoa3/base.bit --buzzer continuous \
  --auto-frequency --band 1000 3000 --frequency-refresh-seconds 5
```

`--buzzer` acepta `off`, `pulsed` y `continuous`. El modo pulsado usa por
defecto 20 ms cada 250 ms. El continuo **no es eléctricamente ininterrumpido**:
el IP actual solo genera pulsos de hasta 1 s y el software los rearma. Para
eliminar esos pequeños cortes hace falta otro diseño RTL y otro bitstream.
`off` aborta el pulso activo, deshabilita el tracker, detiene PCM, limpia los
marcadores y libera HDMI/C920. El registro de servicio, que contiene solo
errores o diagnóstico del proceso, queda en `/run/acoustic-aoa-live.log`.

La pantalla presenta la cámara, una cruz en su centro, el punto PDoA rojo y
el TDoA cian cuando cada uno es válido, además del modo y la frecuencia.
`status` devuelve esos datos y contadores en JSON. Se puede pasar
`--pixel-calibration` con una calibración ya medida. La cruz indica el centro
de imagen; no supone que el centro óptico coincida con el centro del arreglo.
Mover solo la cámara desplaza el buzzer en la imagen sin cambiar el ángulo
acústico real.

Los cambios de modo o rango requieren `off` seguido de otro `on`. Este comando
usa el bitstream suministrado; no lo sintetiza ni genera uno nuevo.
