import argparse,base64,json,math,re,subprocess,threading,time,statistics,sys,shlex,urllib.request,urllib.error,datetime,io
from pathlib import Path
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from PIL import Image
PROFILES=('qwen3_rel1000','qwen25_abs','uitars15','generic_rel1000')
def smart_resize(w,h,factor=28,min_pixels=3136,max_pixels=12845056):
 scale=min(math.sqrt(max_pixels/(w*h)),math.sqrt(min_pixels/(w*h)) if w*h<min_pixels else 1.0); nw=max(factor,round(w*scale/factor)*factor);nh=max(factor,round(h*scale/factor)*factor);return nw,nh
def build_prompt(profile,instruction,w,h):
 if profile=='uitars15':return f"Look at the screenshot and perform exactly one click for: {instruction}. Output Action: click(start_box='(x,y)') using absolute pixels in the smart_resize image ({w}x{h})."
 if profile in ('qwen3_rel1000','generic_rel1000'):return f"Locate this UI target: {instruction}. Return only one point as (x,y), with each coordinate from 0 to 1000 relative to image width and height."
 return f"Locate this UI target: {instruction}. Return only one point as (x,y) in absolute pixels of the provided {w}x{h} image."
def parse_point(text,profile):
 if profile=='uitars15': m=re.search(r"click\s*\(\s*start_box\s*=\s*['\"]\((\d+)\s*,\s*(\d+)\)['\"]",text,re.I)
 else:m=re.search(r"\(?\s*(\d+)\s*[,?]\s*(\d+)\s*\)?",text)
 return tuple(map(int,m.groups())) if m else None
def map_point(p,profile,w,h,original=(1920,1080)):
 if p is None:return None
 if profile in ('qwen3_rel1000','generic_rel1000'):return (p[0]*original[0]/1000,p[1]*original[1]/1000)
 return (p[0]*original[0]/w,p[1]*original[1]/h)
def self_checks():
 samples={'qwen3_rel1000':'(500,500)','generic_rel1000':'(500,500)','qwen25_abs':'(640,360)', 'uitars15':"Action: click(start_box='(644,364)')"};ok=True
 for pr in PROFILES:
  wh=smart_resize(1280,720) if pr=='uitars15' else (1280,720); point=parse_point(samples[pr],pr); mapped=map_point(point,pr,*wh); good=point is not None and abs(mapped[0]-960)<2 and abs(mapped[1]-540)<2 and bool(build_prompt(pr,'Click',*wh));print(('PASS' if good else 'FAIL')+' '+pr+' prompt/parse/map '+str(mapped));ok &= good
 sw,sh=smart_resize(1920,1080);good=sw%28==0 and sh%28==0 and abs(sw/sh-1920/1080)<.04;print(('PASS' if good else 'FAIL')+' smart_resize');return ok and good
def main():
 ap=argparse.ArgumentParser();ap.add_argument('--server');ap.add_argument('--model');ap.add_argument('--mmproj');ap.add_argument('--name',default='model');ap.add_argument('--profile',choices=PROFILES,default='generic_rel1000');ap.add_argument('--resolutions',default='1280x720,1920x1080');ap.add_argument('--port',type=int,default=8080);ap.add_argument('--ctx',type=int,default=16384);ap.add_argument('--out',default='results.json');ap.add_argument('--limit',type=int);ap.add_argument('--dry-run',action='store_true');ap.add_argument('--extra-args',default='');ap.add_argument('--mock-server',action='store_true');a=ap.parse_args()
 if a.dry_run:sys.exit(0 if self_checks() else 1)
 root=Path(__file__).resolve().parent;out=Path(a.out);out.parent.mkdir(parents=True,exist_ok=True);base=f'http://127.0.0.1:{a.port}';proc=None;log=None;httpd=None;stop=threading.Event();samples=[]
 def gpu():
  if a.mock_server:return None
  try:return int(subprocess.check_output(['nvidia-smi','--query-gpu=memory.used','--format=csv,noheader,nounits'],text=True,stderr=subprocess.DEVNULL).splitlines()[0])
  except Exception:return None
 def sampler():
  while not stop.is_set():
   v=gpu()
   if v is not None:samples.append(v)
   stop.wait(.5)
 if a.mock_server:
  class Handler(BaseHTTPRequestHandler):
   def do_GET(self):self.send_response(200);self.end_headers()
   def do_POST(self):
    self.rfile.read(int(self.headers.get('Content-Length','0')));answer="Action: click(start_box='(500,500)')" if a.profile=='uitars15' else '(500,500)';body=json.dumps({'choices':[{'message':{'content':answer}}],'timings':{'prompt_n':100,'prompt_ms':20,'predicted_n':5,'predicted_ms':10}}).encode();self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
   def log_message(self,*args):pass
  httpd=ThreadingHTTPServer(('127.0.0.1',a.port),Handler);threading.Thread(target=httpd.serve_forever,daemon=True).start()
 else:
  log=open(str(out)+'.server.log','w',encoding='utf-8');cmd=[a.server,'-m',a.model,'--mmproj',a.mmproj,'-ngl','99','-fa','on','-c',str(a.ctx),'--jinja','--port',str(a.port),'--host','127.0.0.1']+shlex.split(a.extra_args);proc=subprocess.Popen(cmd,stdout=log,stderr=subprocess.STDOUT)
 threading.Thread(target=sampler,daemon=True).start();records=[];started=datetime.datetime.now(datetime.timezone.utc).isoformat()
 try:
  deadline=time.time()+300
  while True:
   if not a.mock_server and proc.poll() is not None:raise RuntimeError('server exited early; log tail:\n'+Path(str(out)+'.server.log').read_text(errors='replace')[-4000:])
   try:
    with urllib.request.urlopen(base+'/health',timeout=2) as r:
     if r.status==200:break
   except Exception:pass
   if time.time()>deadline:raise RuntimeError('server health timeout (300 s)')
   time.sleep(.5)
  idle=gpu();targets=json.loads((root/'screens'/'targets.json').read_text(encoding='utf-8'));cold_seen=set()
  for screen,data in targets.items():
   image_path=root/'screens'/data['png']
   for res in a.resolutions.split(','):
    w,h=map(int,res.lower().split('x'))
    with Image.open(image_path) as im:
     im=im.convert('RGB').resize((w,h),Image.Resampling.LANCZOS)
     if a.profile=='uitars15':nw,nh=smart_resize(w,h);im=im.resize((nw,nh),Image.Resampling.LANCZOS);iw,ih=nw,nh
     else:iw,ih=w,h
     buf=io.BytesIO();im.save(buf,format='PNG');encoded=base64.b64encode(buf.getvalue()).decode()
    for target in data['targets'][:a.limit]:
     instruction=build_prompt(a.profile,target['instruction'],iw,ih);content=[{'type':'image_url','image_url':{'url':'data:image/png;base64,'+encoded}},{'type':'text','text':instruction}];messages=([{'role':'system','content':'You are a precise UI grounding assistant.'}] if a.profile=='qwen3_rel1000' else [])+[{'role':'user','content':content}];payload=json.dumps({'messages':messages,'temperature':0,'max_tokens':64,'cache_prompt':True}).encode();t0=time.perf_counter()
     req=urllib.request.Request(base+'/v1/chat/completions',payload,{'Content-Type':'application/json'});response=json.loads(urllib.request.urlopen(req,timeout=120).read());wall=(time.perf_counter()-t0)*1000;raw=response['choices'][0]['message'].get('content','');point=parse_point(raw,a.profile);mapped=map_point(point,a.profile,iw,ih);x1,y1,x2,y2=target['bbox'];hit=bool(mapped and x1<=mapped[0]<=x2 and y1<=mapped[1]<=y2);dist=math.hypot((mapped[0]-(x1+x2)/2),(mapped[1]-(y1+y2)/2)) if mapped else None;key=(screen,res);cold=key not in cold_seen;cold_seen.add(key);tim=response.get('timings') or {};records.append({'screen':screen,'target_id':target['id'],'resolution':res,'temperature':'cold' if cold else 'warm','raw_text':raw,'parsed_point':point,'hit':hit,'distance':dist,'wall_ms':wall,'prompt_n':tim.get('prompt_n'),'prompt_ms':tim.get('prompt_ms'),'predicted_n':tim.get('predicted_n'),'predicted_ms':tim.get('predicted_ms')});print(f'{screen}/{target["id"]} {res} hit={hit} {wall:.0f}ms')
  summary={}
  for res in a.resolutions.split(','):
   rr=[r for r in records if r['resolution']==res];cold=[r for r in rr if r['temperature']=='cold'];warm=[r for r in rr if r['temperature']=='warm'];ws=[r['wall_ms'] for r in cold];summary[res]={'n':len(rr),'accuracy_pct':100*sum(r['hit'] for r in rr)/len(rr) if rr else 0,'cold_median_s':statistics.median(ws)/1000 if ws else None,'cold_p90_s':sorted(ws)[max(0,math.ceil(.9*len(ws))-1)]/1000 if ws else None,'warm_median_s':statistics.median([r['wall_ms'] for r in warm])/1000 if warm else None,'prompt_n_cold_median':statistics.median([r['prompt_n'] for r in cold if r['prompt_n'] is not None]) if any(r['prompt_n'] is not None for r in cold) else None,'prefill_tps':statistics.mean([r['prompt_n']*1000/r['prompt_ms'] for r in cold if r['prompt_n'] and r['prompt_ms']]) if any(r['prompt_n'] and r['prompt_ms'] for r in cold) else None,'decode_tps':statistics.mean([r['predicted_n']*1000/r['predicted_ms'] for r in rr if r['predicted_n'] and r['predicted_ms']]) if any(r['predicted_n'] and r['predicted_ms'] for r in rr) else None,'vram_before_mb':None,'vram_idle_mb':idle,'vram_peak_mb':max(samples) if samples else None}
  data={'name':a.name,'model':a.model,'mmproj':a.mmproj,'profile':a.profile,'args':vars(a),'records':records,'summary':summary,'started_at':started,'finished_at':datetime.datetime.now(datetime.timezone.utc).isoformat()};out.write_text(json.dumps(data,indent=2),encoding='utf-8');print('resolution n accuracy cold_s warm_s prefill_tps decode_tps vram_peak_mb');[print(f"{k} {v['n']} {v['accuracy_pct']:.1f}% {v['cold_median_s']} {v['warm_median_s']} {v['prefill_tps']} {v['decode_tps']} {v['vram_peak_mb']}") for k,v in summary.items()]
 finally:
  stop.set()
  if httpd:httpd.shutdown();httpd.server_close()
  if proc and proc.poll() is None:
   proc.terminate()
   try:proc.wait(timeout=10)
   except subprocess.TimeoutExpired:proc.kill();proc.wait()
  if log:log.close()
if __name__=='__main__':main()
