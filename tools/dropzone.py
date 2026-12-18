#!/usr/bin/env python3
"""Lokale WLAN-Dropzone: Musikdateien vom Smartphone-Browser direkt in music/inbox werfen."""
import html
import socket
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

INBOX = Path(__file__).resolve().parent.parent / "music" / "inbox"
PORT = 8080

PAGE = """<!doctype html>
<html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>R-KI // MUSIC DROPZONE</title>
<style>
  body { background:#0a0a0a; color:#e5e5e5; font-family:monospace; padding:24px; max-width:560px; margin:auto; }
  h1 { font-size:1.15rem; letter-spacing:2px; border-bottom:1px solid #333; padding-bottom:10px; }
  label { display:block; border:1px dashed #666; padding:32px 16px; text-align:center; cursor:pointer; margin:20px 0; }
  label:hover { border-color:#fff; background:#141414; }
  input { display:none; }
  #log { white-space:pre-wrap; font-size:0.85rem; color:#9f9; margin-top:16px; }
  ul { padding-left:18px; color:#aaa; font-size:0.85rem; }
</style></head><body>
<h1>R-KI // MUSIC INBOX</h1>
<label>TRACKS ANTIPPEN (FLAC / WAV / MP3)<input id="f" type="file" multiple accept="audio/*,.flac,.wav,.mp3,.ogg,.m4a"></label>
<div id="log">Bereit.</div>
<h3>Aktuell in music/inbox:</h3>
<ul>__FILES__</ul>
<script>
const inp = document.getElementById('f'), log = document.getElementById('log');
inp.onchange = async () => {
  log.textContent = '';
  for (const file of inp.files) {
    log.textContent += `Sende ${file.name} (${(file.size/1048576).toFixed(1)} MB)... `;
    const res = await fetch('/upload', {
      method: 'POST',
      headers: {'X-Filename': encodeURIComponent(file.name)},
      body: file
    });
    log.textContent += res.ok ? 'OK\\n' : `FEHLER (${res.status})\\n`;
  }
  setTimeout(() => location.reload(), 600);
};
</script></body></html>"""


class DropHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        INBOX.mkdir(parents=True, exist_ok=True)
        files = sorted(p.name for p in INBOX.iterdir() if p.is_file())
        items = "".join(f"<li>{html.escape(name)}</li>" for name in files) or "<li>(noch leer)</li>"
        body = PAGE.replace("__FILES__", items).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != "/upload":
            self.send_error(404)
            return
        INBOX.mkdir(parents=True, exist_ok=True)
        raw_name = urllib.parse.unquote(self.headers.get("X-Filename", "track.bin"))
        safe_name = Path(raw_name).name
        length = int(self.headers.get("Content-Length", "0"))
        target = INBOX / safe_name
        remaining = length
        with open(target, "wb") as out:
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                out.write(chunk)
                remaining -= len(chunk)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"OK")


def get_lan_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


if __name__ == "__main__":
    INBOX.mkdir(parents=True, exist_ok=True)
    print(f"Dropzone aktiv -> Im Handy-Browser öffnen: http://{get_lan_ip()}:{PORT}")
    print(f"Zielordner: {INBOX}")
    ThreadingHTTPServer(("0.0.0.0", PORT), DropHandler).serve_forever()
