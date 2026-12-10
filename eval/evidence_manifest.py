"""Hash raw logs without altering them and derive case counts."""
import argparse, hashlib, json
from pathlib import Path
from servicemate.obs.metrics import summarise

def build_manifest(folder):
    folder=Path(folder); records=[]
    for p in sorted(folder.rglob('*.jsonl')):
        s=summarise(p); records.append({'path':p.relative_to(folder).as_posix(),'sha256':hashlib.sha256(p.read_bytes()).hexdigest(),'events':s['events'],'cases':s['eval'],'real_llm_calls':s['real_llm_calls']})
    return {'files':records}

def main():
    p=argparse.ArgumentParser();p.add_argument('folder');p.add_argument('--out',required=True);a=p.parse_args();target=Path(a.out)
    if target.exists(): p.error('Choose a new manifest path')
    data=build_manifest(a.folder)
    if not data['files']:p.error('No JSONL logs found')
    target.write_text(json.dumps(data,indent=2)+'\n');print('Manifested',len(data['files']),'raw logs')

if __name__=='__main__':main()
