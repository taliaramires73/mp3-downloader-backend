import os
import re
import tempfile
import uuid
from typing import Optional

import yt_dlp
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

app = FastAPI(title="MP3 Downloader API")

# Permite acesso do app Android (qualquer origem em uso de testes)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Diretório temporário para downloads
TEMP_DIR = os.environ.get("TEMP_DIR", tempfile.gettempdir())
os.makedirs(TEMP_DIR, exist_ok=True)

COOKIE_FILE = os.environ.get("COOKIE_FILE")


def _safe_filename(name: str) -> str:
    """Remove caracteres inválidos de nomes de arquivo."""
    return re.sub(r'[\\/*?:"<>|]', "", name).strip() or "musica"


def _download_audio(url: str, want_playlist: bool, max_items: Optional[int] = None) -> dict:
    """Baixa áudio em MP3 do link e retorna caminho(s) do(s) arquivo(s)."""
    out_tmpl = os.path.join(TEMP_DIR, f"{uuid.uuid4().hex[:8]}_%(title)s.%(ext)s")

    opts = {
        "format": "bestaudio/best",
        "outtmpl": out_tmpl,
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "0",  # melhor qualidade
            }
        ],
        "quiet": True,
        "no_warnings": True,
        "noplaylist": not want_playlist,  # se quiser playlist, baixa tudo
        "restrictfilenames": False,
        "nooverwrites": True,
        "ignoreerrors": True,  # pula itens com erro em vez de abortar a playlist
        # Tenta contornar o bloqueio de "bot" que hits de datacenter (Render)
        # sofrem do YouTube, testando varios clientes de player.
        "extractor_args": {
            "youtube": {
                "player_client": ["android", "web_embedded", "tv", "web_safari"],
            }
        },
        "retries": 3,
    }

    if max_items and want_playlist:
        opts["playlist_items"] = f"1-{max_items}"

    if COOKIE_FILE and os.path.isfile(COOKIE_FILE):
        opts["cookiefile"] = COOKIE_FILE

    with yt_dlp.YoutubeDL(opts) as ydl:
        try:
            ydl.download([url])
        except Exception as e:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"Erro ao baixar: {e}") from e

    # Encontra arquivos MP3 gerados
    prefix = os.path.dirname(out_tmpl) + os.sep
    base = os.path.basename(out_tmpl).split("%(title)s")[0]
    files = []
    for name in os.listdir(TEMP_DIR):
        if name.startswith(base) and name.endswith(".mp3"):
            full = os.path.join(TEMP_DIR, name)
            files.append(full)

    if not files:
        raise HTTPException(
            status_code=500, detail="Não foi possível gerar o MP3 (pode exigir login ou conteúdo bloqueado)."
        )

    return {"files": files}


@app.get("/")
def health():
    return {"status": "ok", "service": "mp3-downloader"}


@app.get("/ping")
def ping():
    """Endpoint leve usado por serviços de keep-alive (UptimeRobot / cron-job.org)
    para manter o serviço grátis do Render 'acordado' (evita o spin-down de 15min)."""
    return {"pong": True}


@app.get("/info")
def get_info(url: str = Query(..., description="URL do vídeo/playlist")):
    """Consulta metadados (título, duração, canal) sem baixar."""
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "extractor_args": {
            "youtube": {
                "player_client": ["android", "web_embedded", "tv", "web_safari"],
            }
        },
    }
    if COOKIE_FILE and os.path.isfile(COOKIE_FILE):
        opts["cookiefile"] = COOKIE_FILE
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            return {
                "title": info.get("title"),
                "duration": info.get("duration"),
                "uploader": info.get("uploader"),
                "webpage_url": info.get("webpage_url"),
            }
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Erro: {e}") from e


@app.get("/download")
def download(
    url: str = Query(..., description="URL do vídeo ou playlist"),
    playlist: bool = Query(False, description="Baixar a playlist inteira"),
    max_items: Optional[int] = Query(None, description="Máximo de itens da playlist a baixar (testes)"),
):
    """
    Baixa o áudio do link como MP3 e retorna o arquivo.
    Se 'playlist' for true e for uma playlist, baixa todos e empacota em ZIP.
    """
    result = _download_audio(url, playlist, max_items)

    if len(result["files"]) == 1:
        filepath = result["files"][0]
        filename = os.path.basename(filepath)
        return FileResponse(
            path=filepath,
            media_type="audio/mpeg",
            filename=filename,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # Múltiplos arquivos (playlist) - empacota em ZIP
    zip_path = os.path.join(TEMP_DIR, f"playlist_{uuid.uuid4().hex[:8]}.zip")
    import zipfile

    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in result["files"]:
            zf.write(f, arcname=os.path.basename(f))

    return FileResponse(
        path=zip_path,
        media_type="application/zip",
        filename=os.path.basename(zip_path),
    )


# Limpeza simples de arquivos antigos (opcional)
def _cleanup_old_files():
    cutoff = 3600 * 12  # 12 horas
    import time

    now = time.time()
    for name in os.listdir(TEMP_DIR):
        full = os.path.join(TEMP_DIR, name)
        try:
            if os.path.isfile(full) and now - os.path.getmtime(full) > cutoff:
                os.remove(full)
        except OSError:
            pass


@app.on_event("startup")
def _on_startup():
    _cleanup_old_files()
