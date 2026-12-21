"""Local Turkish practice pages with a result log, so web tasks can be verified and touch nothing real."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

EVENTS = []
CSS = """<meta charset=utf-8><style>body{font:18px Segoe UI;margin:40px auto;max-width:900px;color:#222}
input,select,button{font:18px Segoe UI;padding:8px 12px;margin:6px 0}label{display:block;margin-top:14px}
.card{border:1px solid #ccc;border-radius:10px;padding:16px;margin:12px 0;display:flex;justify-content:space-between;align-items:center}
nav{display:flex;gap:24px;border-bottom:1px solid #ccc;padding-bottom:12px}</style>
<script>function send(o){fetch('/event',{method:'POST',body:JSON.stringify(o)})}</script>"""
FORM = CSS + """<title>Kayıt Formu</title><h1>Kayıt Formu</h1>
<label>Ad Soyad<br><input id=ad size=40></label><label>Şehir<br><select id=sehir><option>Seçiniz<option>Adana<option>Ankara
<option>Bursa<option>İstanbul<option>İzmir</select></label><label><input type=checkbox id=onay> Bültene katılmak istiyorum</label>
<button onclick="send({page:'form',ad:ad.value.trim(),sehir:sehir.value.trim(),onay:onay.checked});msg.textContent='Kaydedildi'">Kaydet</button>
<button onclick="ad.value=''">Temizle</button><p id=msg></p>"""
ITEMS = [("Kablolu kulaklık Beta", 349), ("Oyuncu faresi", 420), ("Kablosuz kulaklık Zen", 1299), ("USB kablo", 89),
         ("Kulaklık standı", 199), ("Kablosuz kulaklık Mini", 749), ("Mekanik klavye", 1890), ("Kablosuz kulaklık Pro", 2499)]
SHOP = CSS + """<title>Deneme Mağazası</title><nav><b>Deneme Mağazası</b><span>Ürünler</span><span id=n>Favoriler (0)</span></nav>
<h1>Ürünler</h1>""" + "".join(
    f"<div class=card><div><b>{n}</b><br>{p} TL</div><button onclick=\"send({{page:'shop',item:'{n}'}});this.textContent='Eklendi'\">Favorilere ekle</button></div>"
    for n, p in ITEMS)
NOTE = CSS + "<title>Toplantı Notu</title><h1>Toplantı Notu</h1><p>Toplantı 14 Ocak'ta yapılacak.</p><p>Proje kodu: <b>KARTAL-{code}</b></p><p>Katılımcı sayısı: 12</p>"
CODE = "472"


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        page = {"/form": FORM, "/magaza": SHOP, "/not": NOTE.replace("{code}", CODE)}.get(self.path)
        body = (page or "yok").encode()
        self.send_response(200 if page else 404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        EVENTS.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(204)
        self.end_headers()


def serve(port=8099):
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
