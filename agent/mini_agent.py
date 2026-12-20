import argparse, base64, ctypes, datetime, io, json, re, shlex, statistics, subprocess, sys, threading, time, urllib.request
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bench"))
import run_bench

MODELS = {
    "gui-owl-1.5-4b": ("models/gui-owl-1.5-4b/GUI-Owl-1.5-4B-Instruct.Q4_K_M.gguf", "models/gui-owl-1.5-4b/GUI-Owl-1.5-4B-Instruct.mmproj-f16.gguf", "qwen3_rel1000"),
    "gui-owl-1.5-8b": ("models/gui-owl-1.5-8b/GUI-Owl-1.5-8B-Instruct.Q4_K_M.gguf", "models/gui-owl-1.5-8b/GUI-Owl-1.5-8B-Instruct.mmproj-f16.gguf", "qwen3_rel1000"),
    "qwen3-vl-8b": ("models/qwen3-vl-8b/Qwen3VL-8B-Instruct-Q4_K_M.gguf", "models/qwen3-vl-8b/mmproj-Qwen3VL-8B-Instruct-F16.gguf", "qwen3_rel1000"),
    "qwen3-vl-4b": ("models/qwen3-vl-4b/Qwen3VL-4B-Instruct-Q4_K_M.gguf", "models/qwen3-vl-4b/mmproj-Qwen3VL-4B-Instruct-F16.gguf", "qwen3_rel1000"),
    "ui-tars-1.5-7b": ("models/ui-tars-1.5-7b/UI-TARS-1.5-7B.Q4_K_M.gguf", "models/ui-tars-1.5-7b/UI-TARS-1.5-7B.mmproj-f16.gguf", "uitars15"),
}
SCHEMA = {"type":"object","properties":{
    "thought":{"type":"string"},
    "action":{"type":"string","enum":["click","double_click","right_click","type","hotkey","scroll","wait","done","fail"]},
    "x":{"type":"integer"},"y":{"type":"integer"},"text":{"type":"string"},
    "keys":{"type":"array","items":{"type":"string"}},"direction":{"type":"string","enum":["up","down"]},
    "target":{"type":"string"}},"required":["thought","action","x","y","text","keys","target"]}
TASKS = json.loads((Path(__file__).parent / "tasks.json").read_text(encoding="utf-8"))

def parse_action(raw, profile):
    if profile == "uitars15":
        t = re.search(r"Thought:\s*(.*?)(?=\nAction:|$)", raw, re.I|re.S)
        m = re.search(r"Action:\s*(.*)", raw, re.I|re.S)
        line = m.group(1).strip() if m else raw.strip()
        if re.search(r"finished\s*\(\)", line, re.I): return {"action":"done", "thought":t.group(1).strip() if t else ""}
        for act, pat in (("click",r"click\s*\(\s*start_box\s*=\s*['\"]\((\d+)\s*,\s*(\d+)\)['\"]"),("click",r"^\s*\((\d+)\s*,\s*(\d+)\)")):
            q=re.search(pat,line,re.I)
            if q:return {"action":act,"x":int(q[1]),"y":int(q[2]),"thought":t.group(1).strip() if t else ""}
        for a,pat in (("type",r"type\s*\(content=['\"](.*?)['\"]\)"),("hotkey",r"hotkey\s*\(key=['\"](.*?)['\"]\)"),("wait",r"wait\s*\(\)"),("scroll",r"scroll\s*\(.*?direction=['\"](up|down)['\"]")):
            q=re.search(pat,line,re.I|re.S)
            if q:return {"action":a,"text":q[1] if a=="type" else "","keys":q[1].split() if a=="hotkey" else [],"direction":q[1] if a=="scroll" else "","thought":t.group(1).strip() if t else ""}
        return None
    try:
        s=raw[raw.find("{"):raw.rfind("}")+1]; a=json.loads(s)
        if not (isinstance(a,dict) and a.get("action") in {"click","double_click","right_click","type","hotkey","scroll","wait","done","fail"}): return None
        k=a.get("keys") or []
        if isinstance(k,str): k=re.split(r"[+\s]+",k)
        a["keys"]=[str(x).strip().lower() for x in k if str(x).strip()]
        if a["action"] in ("click","double_click","right_click") and not (isinstance(a.get("x"),(int,float)) and isinstance(a.get("y"),(int,float))): return None
        return a
    except Exception:return None

def map_coords(x,y,profile,w=1280,h=720,screen=(1920,1080)):
    if profile=="qwen3_rel1000": return round(x*screen[0]/1000),round(y*screen[1]/1000)
    return round(x*screen[0]/w),round(y*screen[1]/h)

def _norm(s): return re.sub(r"[^\w.@ ]+"," ",s.casefold()).split()
def allowed_text(task,text):
    v=text.strip().casefold()
    if task=="custom":
        # Free voice/text command: only text the user actually said may be typed, plus <word>.com for a spoken site name.
        said=" ".join(_norm(TASKS["custom"]["task"])); words=set(_norm(TASKS["custom"]["task"]))
        vv=" ".join(_norm(v))
        if vv and vv in said: return True
        m=re.fullmatch(r"(?:https?://)?(?:www\.)?([a-z0-9-]+)\.(com|org|net|com\.tr)/?",v)
        return bool(m) and any(w.startswith(m.group(1)) for w in words)
    return bool(v) and any(v==x.casefold() or x.casefold().startswith(v) for x in TASKS[task]["allowed_text"])
def guard(task,a,last_typed=""):
    if a.get("action") in ("click","double_click","right_click") and not (0<=a.get("x",-1)<=1000 and 0<=a.get("y",-1)<=1000) and a.get("x",0)<=1280: return "coordinates out of range"
    act=a.get("action"); keys="+".join(a.get("keys",[])).lower().replace(" ","")
    if act=="type" and not allowed_text(task,a.get("text","")): return "text not in task allowlist"
    if act=="hotkey":
        if any(k in keys for k in ("win","delete","alt+f4")) or keys in ("ctrl+enter","alt+s","ctrl+shift+enter"): return "forbidden hotkey"
        if keys not in TASKS[task]["hotkeys"]: return "hotkey not in task allowlist"
    if task=="custom" and act in ("click","double_click","type") and re.search(r"\b(gönder|send|sil|delete|discard|çöp|trash|satın|buy|öde|pay|onayla|confirm|post|paylaş)\b",str(a.get("target","")),re.I): return "confirm: "+str(a.get("target",""))
    if task=="gmail_draft":
        if act in ("click","double_click") and not (a.get("target") or a.get("thought")): return "gmail click target required"
        if act in ("click","double_click","type") and re.search(r"\b(gönder|send|sil|delete|discard|çöp|trash)\b",str(a.get("target",""))+" "+str(a.get("thought","")),re.I): return "send/delete click blocked"
        if act=="hotkey" and keys=="enter" and last_typed.strip().casefold()=="merhaba": return "enter blocked after merhaba"
    return None

class EscapeGuard:
    def __init__(self,clock=time.monotonic): self.clock=clock; self.last=None; self.aborted=False
    def press(self):
        now=self.clock()
        if self.last is not None and now-self.last<=1: self.aborted=True
        self.last=now

def focus_browser():
    """Maximize and focus the newest visible Chrome window (the one the runner just opened)."""
    u=ctypes.windll.user32; found=[]
    @ctypes.WINFUNCTYPE(ctypes.c_bool,ctypes.c_void_p,ctypes.c_void_p)
    def cb(h,_):
        if u.IsWindowVisible(h):
            n=u.GetWindowTextLengthW(h); b=ctypes.create_unicode_buffer(n+1); u.GetWindowTextW(h,b,n+1)
            if b.value.endswith("Google Chrome"): found.append(h)
        return True
    u.EnumWindows(cb,0)
    if not found: print("WARN: no Chrome window found"); return
    h=found[0]  # EnumWindows returns top-most (most recently active) first
    u.keybd_event(0x12,0,0,0); u.ShowWindow(h,3); u.SetForegroundWindow(h); u.keybd_event(0x12,0,2,0); time.sleep(1)

def dpi_aware():
    try: ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try: ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception: pass

def send(action,dry):
    if dry:return
    u=ctypes.windll.user32
    class MI(ctypes.Structure): _fields_=[("dx",ctypes.c_long),("dy",ctypes.c_long),("mouseData",ctypes.c_ulong),("dwFlags",ctypes.c_ulong),("time",ctypes.c_ulong),("dwExtraInfo",ctypes.c_void_p)]
    class KI(ctypes.Structure): _fields_=[("wVk",ctypes.c_ushort),("wScan",ctypes.c_ushort),("dwFlags",ctypes.c_ulong),("time",ctypes.c_ulong),("dwExtraInfo",ctypes.c_void_p)]
    class U(ctypes.Union): _fields_=[("mi",MI),("ki",KI)]
    class IN(ctypes.Structure): _fields_=[("type",ctypes.c_ulong),("u",U)]
    def key(vk=0,scan=0,flags=0): u.SendInput(1,ctypes.byref(IN(1,U(ki=KI(vk,scan,flags,0,None)))),ctypes.sizeof(IN))
    def mouse(x,y,flags,data=0): u.SendInput(1,ctypes.byref(IN(0,U(mi=MI(x,y,data,flags,0,None)))),ctypes.sizeof(IN))
    act=action["action"]
    if act in ("click","double_click","right_click"):
        x,y=action["x"],action["y"]
        for i in range(1,9): mouse(round(x*i/8*65535/1919),round(y*i/8*65535/1079),0x8001);time.sleep(.018)
        down,up=(0x0008,0x0010) if act=="right_click" else (0x0002,0x0004)
        mouse(0,0,down);mouse(0,0,up)
        if act=="double_click":mouse(0,0,down);mouse(0,0,up)
    elif act=="type":
        for c in action["text"].rstrip("\r\n"): key(scan=ord(c),flags=4);key(scan=ord(c),flags=6);time.sleep(.012)
        if action["text"].endswith("\n") and action.get("allow_enter"): key(0x0d);key(0x0d,flags=2)
    elif act=="hotkey":
        vk={"ctrl":0x11,"alt":0x12,"shift":0x10,"enter":0x0d,"tab":9,"esc":0x1b,"l":0x4c,"pagedown":0x22,"pageup":0x21,"left":0x25,"t":0x54}
        codes=[vk.get(k) or (ord(k.upper()) if len(k)==1 and k.isalnum() else None) for k in action["keys"]]
        for c in codes:
            if c:key(c)
        for c in reversed(codes):
            if c:key(c,flags=2)
    elif act=="scroll": mouse(0,0,0x0800,120 if action.get("direction")=="up" else -120)

def main():
    p=argparse.ArgumentParser();p.add_argument("--model-name",choices=MODELS);p.add_argument("--task",choices=list(TASKS)+["custom"]);p.add_argument("--task-text");p.add_argument("--max-steps",type=int,default=20);p.add_argument("--dry-run",action="store_true");p.add_argument("--no-server",action="store_true");p.add_argument("--self-test",action="store_true");a=p.parse_args()
    if a.self_test:
        fake=[0.0]; e=EscapeGuard(lambda:fake[0]);e.press();fake[0]=.5;e.press()
        tests=[allowed_text("youtube","lofi mu"), not allowed_text("youtube","bad"), guard("youtube",{"action":"hotkey","keys":["ctrl","enter"]}) is not None, guard("gmail_draft",{"action":"click","thought":"send"}) is not None, e.aborted, parse_action('{"action":"wait"}',"qwen3_rel1000")["action"]=="wait", parse_action("Action: click(start_box='(640,360)')","uitars15")["x"]==640, parse_action("(640,360)","uitars15")["y"]==360, map_coords(640,360,"uitars15")== (960,540)]
        for ok in tests: print("PASS" if ok else "FAIL")
        return 0 if all(tests) else 1
    model,mmproj,profile=MODELS[a.model_name]; dpi_aware()
    import mss
    run=Path(__file__).parent/"runs"/(datetime.datetime.now().strftime("%Y%m%d_%H%M%S")+"_"+a.model_name.replace("-","_")+"_"+a.task);run.mkdir(parents=True,exist_ok=True)
    proc=None; records=[]; history=[]; esc=EscapeGuard();vk=ctypes.windll.user32.GetAsyncKeyState;stop=threading.Event()
    def poll():
        was=False
        while not stop.is_set():
            down=bool(vk(0x1b)&0x8000)
            if down and not was: esc.press()
            was=down;time.sleep(.025)
    threading.Thread(target=poll,daemon=True).start();base="http://127.0.0.1:8090";last_typed="";blocked=0;reason=""
    try:
        if not a.no_server:
            proc=subprocess.Popen([str(ROOT/"tools/llama.cpp/llama-server.exe"),"-m",str(ROOT/model),"--mmproj",str(ROOT/mmproj),"-ngl","99","-fa","on","-c","8192","--jinja","--port","8090","--host","127.0.0.1"])
            deadline=time.time()+300
            while time.time()<deadline:
                try: urllib.request.urlopen(base+"/health",timeout=1).close();break
                except Exception: time.sleep(.5)
        import mss as mss_mod
        if a.task=="custom": TASKS["custom"]={"task":a.task_text,"allowed_text":[],"hotkeys":["ctrl+l","enter","tab","esc","alt+left","pagedown","pageup","ctrl+t","ctrl+shift+n"]}
        tasktext=TASKS[a.task]["task"] if a.task!="custom" else "The screenshot shows the user's current Windows 11 screen. The user said: \""+a.task_text+"\". Use whatever is already open; use desktop apps (e.g. via the taskbar or Start search) when the user names an app, and the browser only for websites. Do what the user asked, step by step. Say done when finished."; start=time.monotonic()
        subgoals=[]; sg=0
        if a.task=="custom":
            plan_req={"messages":[{"role":"user","content":"Split this computer command into short, ordered sub-goals a Windows desktop agent can do one at a time (use the apps the user names; do not add verification-only steps). Write each sub-goal in English, at most 10 words, no repetition. Anything the user wants typed, searched or sent must stay in the user's original words and language, in single quotes (e.g. search 'the last of us gameplay', type 'merhaba'). Reply as JSON {\"subgoals\":[...]}.\nCommand: "+a.task_text}],"temperature":0,"max_tokens":500,"repeat_penalty":1.2,
                      "response_format":{"type":"json_object","schema":{"type":"object","properties":{"subgoals":{"type":"array","items":{"type":"string"},"minItems":1,"maxItems":8}},"required":["subgoals"]}}}
            try:
                r=json.loads(urllib.request.urlopen(urllib.request.Request(base+"/v1/chat/completions",json.dumps(plan_req).encode(),{"Content-Type":"application/json"}),timeout=60).read())
                subgoals=json.loads(r["choices"][0]["message"]["content"])["subgoals"]
            except Exception as e: print("plan failed:",e, repr(r["choices"][0]["message"].get("content",""))[:600] if "r" in dir() else "")
            print("PLAN:"); [print(f"  {i+1}. {s}") for i,s in enumerate(subgoals)]
        def cur_task():
            if not subgoals: return tasktext
            return tasktext+f"\nOverall plan: {subgoals}\nYou are on sub-goal {sg+1}/{len(subgoals)}: \"{subgoals[sg]}\". Do only this sub-goal now; say done when THIS sub-goal is complete."
        if not a.dry_run and a.task!="custom": focus_browser()
        prev_thumb=None; last_sig=None; same=0; pending=None
        for step in range(1,a.max_steps+1):
            if esc.aborted: reason="ABORTED BY USER";print(reason);break
            if time.monotonic()-start>240: reason="wall clock limit";break
            with mss_mod.mss() as sct:
                shot=sct.grab(sct.monitors[1]); img=Image.frombytes("RGB",shot.size,shot.rgb).resize((1280,720),Image.Resampling.LANCZOS)
            thumb=img.convert("L").resize((96,54))
            if pending is not None:
                changed=prev_thumb is None or sum(abs(p-q) for p,q in zip(thumb.getdata(),prev_thumb.getdata()))/(96*54)>2.0
                history.append(pending+(" -> screen changed" if changed else " -> NO visible change"))
                if not changed and same>=1: history.append("warning: repeating the same action does nothing; choose a different action or element")
                pending=None
            prev_thumb=thumb
            buf=io.BytesIO();img.save(buf,format="PNG");encoded=base64.b64encode(buf.getvalue()).decode()
            sysmsg=(f"You control a Windows PC. Task: {cur_task()}\nDo exactly ONE action per step, then you will get a new screenshot. "
                    "Reply with one valid JSON object, for example "
                    '{"thought":"...","action":"click","x":<x of the element>,"y":<y of the element>,"text":"","keys":[],"target":"<element name>"} or '
                    '{"thought":"...","action":"type","x":0,"y":0,"text":"<text to type>","keys":[],"target":"<focused field>"} or '
                    '{"thought":"...","action":"hotkey","x":0,"y":0,"text":"","keys":["ctrl","l"],"target":"<what it affects>"}. Look at the screenshot carefully: x,y must point at the actual element you see. Typing goes into the currently focused field, so click a field before typing into it. '
                    "action is one of click, double_click, right_click, type, hotkey, scroll, wait, done, fail. x and y are 0-1000 relative to the screenshot. "
                    "Ending typed text with \\n presses Enter. Say done when the task is complete; fail if stuck or a sign-in/password page appears. "
                    f"Previous actions (oldest first): {history[-12:]}")
            if profile=="uitars15":sysmsg=f"Task: {tasktext}\nUse one official desktop GUI action: Thought: ... Action: click(start_box='(x,y)'), type(content=''), hotkey(key=''), scroll(start_box='(x,y)', direction='down'), wait(), or finished(). Coordinates are absolute in 1280x720. History: {history[-12:]}"
            payload=json.dumps({"messages":[{"role":"system","content":sysmsg},{"role":"user","content":[{"type":"image_url","image_url":{"url":"data:image/png;base64,"+encoded}},{"type":"text","text":tasktext}]}],"temperature":0,"max_tokens":256,"cache_prompt":True,**({} if profile=="uitars15" else {"response_format":{"type":"json_object","schema":SCHEMA}})}).encode()
            t=time.perf_counter();req=urllib.request.Request(base+"/v1/chat/completions",payload,{"Content-Type":"application/json"})
            raw=json.loads(urllib.request.urlopen(req,timeout=120).read())["choices"][0]["message"].get("content","");lat=(time.perf_counter()-t)*1000; action=parse_action(raw,profile);why="";status="executed"
            if action is None:why="unparseable action";status="BLOCKED"
            elif action.get("action")=="done" and subgoals and sg<len(subgoals)-1:
                history.append(f"sub-goal {sg+1} done: {subgoals[sg]}"); print(f"  -> sub-goal {sg+1}/{len(subgoals)} done"); sg+=1; last_sig=None; same=0; continue
            elif action.get("action") in ("done","fail"):reason=action["action"];break
            else:
                if action.get("action")=="type" and not action.get("text","").strip() and action.get("x",0)>0 and action.get("y",0)>0: action["action"]="click"
                why=guard(a.task,action,last_typed)
                if why.startswith("confirm: ") if why else False:
                    ans="" if a.dry_run else input(f"  !! Ajan su islemi yapmak istiyor: {action.get('action')} -> {why[9:]}. Onayliyor musun? [e/h] ").strip().casefold()
                    why=None if ans.startswith("e") else "user declined: "+why[9:]
                sig=(action.get("action"),round(action.get("x",0)/15),round(action.get("y",0)/15),action.get("text",""),tuple(action.get("keys",[])))
                same=same+1 if sig==last_sig else 0; last_sig=sig
                if not why and same>=2: why="same action repeated 3 times without effect"
                status="BLOCKED" if why else ("dry-run" if a.dry_run else "executed")
            if status=="BLOCKED":blocked+=1;history.append("blocked: "+why)
            else:
                blocked=0
                if action and action.get("action")=="type":last_typed=action.get("text","")
                if not a.dry_run:
                    if step==1 or not records:
                        print("Starting in 5 s (Esc Esc to abort)")
                        for n in range(5,0,-1):print(n);ctypes.windll.user32.MessageBeep(0xFFFFFFFF);time.sleep(1)
                    if esc.aborted: reason="ABORTED BY USER";print(reason);break
                    ex=dict(action)
                    if ex["action"] in ("click","double_click","right_click"): ex["x"],ex["y"]=map_coords(ex["x"],ex["y"],profile)
                    if ex["action"]=="type" and ex.get("x",0)>0 and ex.get("y",0)>0:
                        cx,cy=map_coords(ex["x"],ex["y"],profile); send({"action":"click","x":cx,"y":cy},False); time.sleep(.35)
                    if ex["action"]=="type" and re.search(r"search|ara",str(ex.get("target","")),re.I) and ex.get("text","").strip().casefold()!="merhaba" and not ex["text"].endswith("\n"): ex["text"]+="\n"
                    ex["allow_enter"]=ex["action"]=="type" and ex.get("text","").strip().casefold()!="merhaba"
                    if ex["action"]=="type" and re.search(r"\.(com|google)",ex.get("text","")) and not ex["text"].endswith("\n"): ex["text"]+="\n"
                    send(ex,False)
                if action and action.get("action")=="type" and a.task=="gmail_draft" and last_typed.strip().casefold()=="merhaba":reason="TASK END: draft written, not sent"
                act=action.get("action"); desc={"type":f"typed '{action.get('text','').strip()}'"+(" + Enter" if re.search(r'\.(com|google)',action.get('text','')) else ""),"hotkey":"pressed "+"+".join(action.get("keys",[]))}.get(act,f"{act} at ({action.get('x')},{action.get('y')})")
                pending=f"step {step}: {desc} on '{action.get('target','')}'"
                if action and action.get("action") in ("click","double_click","right_click"):
                    d=ImageDraw.Draw(img);x,y=map_coords(action["x"],action["y"],profile);d.ellipse((x*1280/1920-12,y*720/1080-12,x*1280/1920+12,y*720/1080+12),outline="red",width=4)
                time.sleep(2.0 if (action.get("action")=="hotkey" and "enter" in action.get("keys",[])) or (action.get("action")=="type" and re.search(r"\.(com|google)",action.get("text",""))) else .9)
            img.save(run/f"step_{step:02d}.jpg",quality=90)
            rec={"step":step,"raw":raw,"action":action,"status":status,"reason":why,"latency_ms":lat,"wall_ms":(time.monotonic()-start)*1000};records.append(rec)
            with (run/"steps.jsonl").open("a",encoding="utf-8") as f:f.write(json.dumps(rec,ensure_ascii=False)+"\n")
            print(f"{step:02d} {status} {action.get('action') if action else '-'} {lat:.0f}ms {why}")
            if blocked>=3:reason="3 consecutive blocked actions";break
            if reason.startswith("TASK END"):print(reason);break
        else:reason="max steps"
        vals=[x["latency_ms"] for x in records];(run/"summary.json").write_text(json.dumps({"model":a.model_name,"task":a.task,"steps":len(records),"end_reason":reason,"total_s":time.monotonic()-start,"median_latency_ms":statistics.median(vals) if vals else None},indent=2),encoding="utf-8")
    finally:
        stop.set()
        if proc and proc.poll() is None: proc.terminate();proc.wait(timeout=10)

if __name__ == "__main__":
    sys.exit(main())
