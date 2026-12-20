import argparse,json,statistics
from pathlib import Path
def fmt(x):return '-' if x is None else f'{x:.2f}'
def write_summary(root):
 rows=[]
 for f in root.glob('*.json'):
  if f.name=='targets.json':continue
  try:d=json.loads(f.read_text(encoding='utf-8'))
  except Exception:continue
  for res,s in d.get('summary',{}).items():rows.append([d.get('name',f.stem),res,s.get('accuracy_pct'),s.get('cold_median_s'),s.get('cold_p90_s'),s.get('warm_median_s'),s.get('prefill_tps'),s.get('decode_tps'),s.get('vram_peak_mb')])
 lines=['# Benchmark summary','','| Model | Resolution | Accuracy % | Cold median/p90 s | Warm median s | Prefill tok/s | Decode tok/s | VRAM peak MB |','|---|---:|---:|---:|---:|---:|---:|---:|']
 for r in rows:lines.append(f'| {r[0]} | {r[1]} | {fmt(r[2])} | {fmt(r[3])}/{fmt(r[4])} | {fmt(r[5])} | {fmt(r[6])} | {fmt(r[7])} | {fmt(r[8])} |')
 (root/'summary.md').write_text('\n'.join(lines)+'\n',encoding='utf-8')
def main():
 p=argparse.ArgumentParser();p.add_argument('results_dir',nargs='?');p.add_argument('--self-test',action='store_true');a=p.parse_args()
 if a.self_test:
  import tempfile
  with tempfile.TemporaryDirectory() as t:
   root=Path(t);(root/'fake.json').write_text(json.dumps({'name':'fake','summary':{'1280x720':{'accuracy_pct':50,'cold_median_s':1,'cold_p90_s':2,'warm_median_s':.5,'prefill_tps':10,'decode_tps':5,'vram_peak_mb':100}}}));write_summary(root);assert 'fake' in (root/'summary.md').read_text();print('PASS summarize self-test')
 elif a.results_dir:write_summary(Path(a.results_dir))
 else:p.error('results_dir required unless --self-test')
if __name__=='__main__':main()
