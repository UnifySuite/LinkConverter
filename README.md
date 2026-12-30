# UnifySuite — Link Converter

Descargador inteligente de contenido multimedia. Parte del ecosistema **UnifySuite**.

## Plataformas soportadas
YouTube, TikTok, Instagram, X / Twitter, Facebook, Vimeo, Twitch, SoundCloud, Imgur, Pinterest e imágenes directas.

## Formatos disponibles
- **Video**: MP4, MKV (calidad Máxima, 1080p, 720p, 480p)
- **Audio**: MP3, M4A, WAV
- **Imágenes**: JPG, PNG, WEBP (conversión real con Pillow)

## Instalación
```powershell
pip install -r requirements.txt
```

## Ejecución
```powershell
python main.py
```

## Desarrollo y pruebas
```powershell
ruff check apps core main.py tests
pytest
```

> FFmpeg se resuelve automáticamente desde el `PATH`, `~/.unifysuite/bin` o `imageio-ffmpeg`.
> Si colocas un binario actualizado de `yt-dlp.exe` en `~/.unifysuite/bin/`, la aplicación lo priorizará automáticamente.
> Parte del ecosistema [UnifySuite](https://github.com/UnifySuite)
