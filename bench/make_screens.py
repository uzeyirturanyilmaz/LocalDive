import argparse, json, os, subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parent
# x,y,w,h,label,instruction; deliberately separated target rectangles.
DATA={
"settings":[("gear",30,30,38,38,"?","Click the settings icon"),("title",330,90,400,42,"Ayarlar","'Ayarlar' ba?l???na t?kla"),("search",330,150,500,44,"Ayar ara","Click the search box"),("wifi",330,235,650,58,"Wi-Fi","'Wi-Fi' sat?r?na t?kla"),("bluetooth",330,315,650,58,"Bluetooth","Click Bluetooth"),("toggle",1100,250,42,24,"On","Click the Wi-Fi switch"),("privacy",330,410,650,58,"Gizlilik","'Gizlilik' sat?r?n? a?"),("save",1120,920,120,48,"Kaydet","'Kaydet' d??mesine t?kla"),("cancel",980,920,120,48,"?ptal","'?ptal' d??mesine t?kla")],
"explorer":[("back",24,20,38,38,"?","Click back"),("address",300,20,650,42,"Bu bilgisayar","Click the address bar"),("search",1240,20,520,42,"Ara","Click the search box"),("home",40,130,200,44,"Giri?","'Giri?' sat?r?na t?kla"),("downloads",40,195,200,44,"?ndirilenler","Click Downloads"),("docs",300,180,700,58,"Belgeler","'Belgeler' klas?r?n? se?"),("pictures",300,260,700,58,"Resimler","Click Resimler"),("folder",300,340,700,58,"Projeler","'Projeler' klas?r?ne t?kla"),("menu",1830,20,38,38,"?","Click the menu icon")],
"mail":[("logo",30,25,95,42,"Mail","Click Mail"),("compose",30,105,180,50,"Yeni ileti","'Yeni ileti' d??mesine t?kla"),("drafts",30,235,190,42,"Taslaklar","Click Taslaklar"),("to",330,120,920,46,"Kime","Click the recipient field"),("subject",330,195,920,46,"Konu","'Konu' alan?na t?kla"),("body",330,275,1050,420,"?leti yaz","Click the message body"),("send",330,740,120,48,"G?nder","'G?nder' d??mesine t?kla"),("attach",480,746,36,36,"??","Click the attachment icon"),("priority",550,746,36,36,"?","Click the priority icon")]}
def main():
 ap=argparse.ArgumentParser()
 ap.add_argument("--render", action="store_true")
 ap.add_argument("--renderer", type=Path, default=os.environ.get("LOCALDIVE_SCREEN_RENDERER"),
                 help="cloudex-screenshot.ps1 yolu (veya LOCALDIVE_SCREEN_RENDERER)")
 a=ap.parse_args()
 if a.render and (a.renderer is None or not a.renderer.is_file()):
  ap.error("--render için geçerli bir --renderer veya LOCALDIVE_SCREEN_RENDERER yolu gerekli")
 dest=ROOT/"screens";dest.mkdir(exist_ok=True); out={}
 for name,items in DATA.items():
  blocks=[]; targets=[]
  for ident,x,y,w,h,label,inst in items:
   blocks.append(f'<div class="target" style="left:{x}px;top:{y}px;width:{w}px;height:{h}px">{label}</div>');targets.append({"id":ident,"bbox":[x,y,x+w,y+h],"instruction":inst})
  shell="""<!doctype html><meta charset=utf-8><style>*{box-sizing:border-box}body{margin:0;width:1920px;height:1080px;background:#f3f5f8;color:#20252d;font:16px 'Segoe UI',Arial}.bar{height:64px;background:#fff;border-bottom:1px solid #d8dce3}.window{position:absolute;left:240px;top:90px;width:1440px;height:920px;background:#fff;border:1px solid #d6dbe3;border-radius:12px;box-shadow:0 10px 35px #0002}.target{position:absolute;display:flex;align-items:center;padding:10px;background:#f4f6f9;border:1px solid #cdd3dc;border-radius:7px;z-index:2}.target:nth-of-type(3){background:white} .caption{position:absolute;left:270px;top:115px;font-size:24px;font-weight:600}</style><div class=bar></div><div class=window></div><div class=caption>"""+name.title()+"</div>"+"".join(blocks)
  hp=dest/(name+".html");hp.write_text(shell,encoding="utf-8");out[name]={"png":name+".png","targets":targets}
  if a.render: subprocess.run(["powershell","-NoProfile","-ExecutionPolicy","Bypass","-File",str(a.renderer.resolve()),"-Html",str(hp),"-Out",str(dest/(name+".png")),"-W","1920","-H","1080"],check=True)
 (dest/"targets.json").write_text(json.dumps(out,ensure_ascii=False,indent=2),encoding="utf-8")
if __name__=="__main__":main()
