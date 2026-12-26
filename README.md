# Espectro

Visualizador en tiempo real de la música que suena en tu PC y reproductor de MP3, para Windows. Captura la salida de audio (Spotify, YouTube, lo que sea) y la pinta a 60 fps. Además, una IA separa en vivo **voz, batería, bajo y el resto**.

![Espectro en marcha](docs/captura.png)

También abre tus archivos:

![Reproduciendo un archivo](docs/reproductor.png)

## Instalar

Descarga `Espectro-Setup-x.y.z.exe` de [Releases](../../releases/latest) y ábrelo. No pide administrador y no necesita Python ni nada más.

El instalador no está firmado, así que Windows puede avisar con «Windows protegió su PC». Para seguir: *Más información → Ejecutar de todas formas*.

Requisitos: Windows 10 (1903) u 11 de 64 bits. No hace falta gráfica dedicada.

## Qué se ve

- **Espectrograma** con scroll continuo.
- **Espectro** con estela, media y picos.
- **Forma de onda** coloreada por graves, medios y agudos.
- **Pistas separadas por IA**: cada una en su carril. La IA necesita oír un poco de lo que viene, así que va con un retraso fijo; a la derecha de la línea se ve la silueta gris de la mezcla.
- **Estéreo**, correlación, nivel y sonoridad (LUFS).

## Reproductor

Abre MP3, FLAC, WAV, M4A, AAC, OGG y Opus con doble clic, con el botón *Abrir música* o arrastrándolos a la ventana. Al abrir un archivo, la lista es su carpeta; si abres varios, solo esos. Funcionan las teclas multimedia. WMA no es compatible.

Para que la música se abra siempre con Espectro, deja marcada la última casilla del instalador y elígelo en los Ajustes de Windows, o haz clic derecho en un MP3 → *Abrir con → Elegir otra aplicación → Espectro → Siempre*. Windows no permite que un programa lo haga por su cuenta.

## Karaoke

Solo al reproducir un archivo: con una canción abierta aparece un micrófono en el reproductor (tecla `K`). Una IA separa la canción entera mientras sigue sonando y, al terminar, regulas la voz de 0 a 100 %. Con el procesador tarda del orden de lo que dura la canción; después queda guardada y entra en unos segundos.

La letra sale en grande sobre el visualizador. Se usa el `.lrc` que haya junto a la canción con su mismo nombre y, si no hay, se puede buscar en [LRCLIB](https://lrclib.net) con tu permiso. Si no acierta, con *Otra* eliges entre las que ha encontrado viendo cómo empiezan. Si va adelantada o atrasada, se ajusta con `,` y `.`, y se recuerda para esa canción.

Las canciones preparadas ocupan unos 21 MB por minuto. El límite (2 GB) se cambia en el mismo panel, y al llegar se borran las que llevan más tiempo sin sonar. Máximo, 15 minutos por canción.

## Controles

| Tecla | Acción |
|---|---|
| `F` | Pantalla completa |
| `O` | Abrir música |
| `Espacio` | Pausa la música o, si no hay archivo abierto, la imagen |
| `←` `→` / `↑` `↓` | Saltar 5 s / volumen |
| `P` `N` / `S` / `L` | Anterior, siguiente / aleatorio / lista |
| `K` / `V` | Karaoke / mostrar u ocultar la letra |
| `,` `.` | Adelantar o atrasar la letra 0,1 s |
| `+` / `-` | Más o menos segundos en pantalla |
| `B` | Brillo |
| `I` | IA: automática → procesador → apagada (también con clic en su texto) |
| Doble clic | Ampliar un panel |

## Cómo se adapta a cada equipo

El primer arranque prueba los motores de IA disponibles y recuerda el mejor:

| Equipo | Motor |
|---|---|
| Gráfica dedicada (NVIDIA, AMD, Intel Arc) | DirectML |
| Gráfica integrada Intel | OpenVINO o DirectML, si compensa frente al procesador |
| Cualquier otro | Procesador |

Antes de usar una gráfica compara su resultado con el del procesador. Si un driver falla, descarta ese motor y sigue con otro. Si el dibujo no llega a 60 fps, baja la resolución interna, y con la ventana minimizada la IA se para.

Retraso de las pistas medido en un Ryzen 5 3600: unos 0,3 s con una RTX 3060 Ti y 1,5 s solo con el procesador. En gráficas integradas aún no está medido.

## Privacidad

Todo el sonido se procesa en tu PC: no graba ni envía nada de lo que suena. Lo único que puede salir a internet es la búsqueda de letras del karaoke, y viene desactivada: la primera vez te enseña qué va a enviar y tú decides. Se envían a `lrclib.net` el artista, el título, el álbum y la duración de la canción; como cualquier web, también ve tu dirección IP. El permiso se quita en el panel del karaoke, y con un `.lrc` junto a la canción no se busca nada.

La ventana habla con el motor por `127.0.0.1` y se rechazan las conexiones de otras webs.

Los ajustes, el registro y las canciones y letras del karaoke están en `%LOCALAPPDATA%\Espectro`; se borran al desinstalar.

## Desde el código

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python app.py --no-stems
```

Para la IA hace falta el modelo en `models/` (160 MB, no está en el repositorio). Se genera en un entorno con `torch`, `torchaudio`, `demucs` y `onnx`:

```powershell
python tools/export_model.py models
```

Para crear el instalador, con [Inno Setup 6](https://jrsoftware.org/isinfo.php) y `pyinstaller`: `tools\build.ps1`. Si la ruta de la carpeta es muy larga, Windows puede no cargar las librerías: usa una corta.

Pruebas: `python -m unittest discover tests`. Para medir el karaoke con tus canciones: `python tools/probar_karaoke.py`.

Opciones útiles: `--demo` (música de prueba), `--file x.wav`, `--no-stems`, `--selftest informe.json`.

## Licencia

[MIT](LICENSE). Usa HTDemucs, de Meta, y otros componentes: [THIRD_PARTY.md](THIRD_PARTY.md).

---

**English:** real-time visualizer for whatever is playing on your Windows PC, plus a music file player, with live AI separation into vocals, drums, bass and other, and a karaoke mode for your own files. Works on any GPU or CPU. Grab the installer from [Releases](../../releases/latest).
