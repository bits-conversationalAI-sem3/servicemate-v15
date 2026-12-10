"""Reproducible controlled comparisons; preserve all raw logs and failures."""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
from servicemate.obs.metrics import summarise, monthly_cost


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--provider', choices=['stub','ollama','openai'], default='stub')
    p.add_argument('--models', nargs='+')
    p.add_argument('--out')
    p.add_argument('--repeat', type=int, default=1, help='independent full runs per arm')
    p.add_argument('--planner', choices=['scripted','llm'], default='scripted',
                   help='keep scripted for controlled model/prompt comparison')
    p.add_argument('--arms', nargs='+', help='select named arms; omit for all')
    a = p.parse_args(argv)
    if a.repeat < 1: p.error('--repeat must be >=1')
    models = a.models or (['stub'] if a.provider=='stub' else ['llama3.2:3b','qwen2.5:3b'])
    if a.provider=='stub' and models!=['stub']: p.error('offline experiment requires model stub')
    if len(set(models)) != len(models): p.error('duplicate model names')
    arms = [('react-v2',models[0],[]),('baseline',models[0],['--baseline']),
            ('confirmation-unoptimized',models[0],['--no-confirmation-optimization']),
            ('summary-memory',models[0],['--short-term','summary']),
            ('proportional-budget',models[0],['--budget-policy','proportional']),
            ('recency-retriever',models[0],['--retriever','recency'])]
    # Stub deliberately has no prompt/temperature quality experiment: it does
    # not use these generation settings. They are real-provider experiments.
    if a.provider!='stub':
        arms += [('prompt-v1',models[0],['--prompt','v1']),('temperature-03',models[0],['--temperature','0.3'])]
        arms += [(f'model-{i+2}',m,[]) for i,m in enumerate(models[1:])]
    if a.arms:
        if not set(a.arms) <= {x[0] for x in arms}: p.error('Unknown/unavailable arm')
        arms = [x for x in arms if x[0] in a.arms]
    out = Path(a.out or ('evidence/experiments-' + datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')))
    if out.exists(): p.error('Choose a new output directory')
    out.mkdir(parents=True)
    rows=[]
    for n in range(1,a.repeat+1):
        for name, model, flags in arms:
            stem = name if a.repeat==1 else f'{name}-repeat-{n}'
            log = out/(stem+'.jsonl')
            cmd = [sys.executable,'-m','eval.run_eval','--provider',a.provider,'--model',model,
                   '--planner',a.planner,'--log',str(log),*flags]
            print(f'Running {stem}: {model}',flush=True)
            proc = subprocess.run(cmd,text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT)
            (out/(stem+'.txt')).write_text(proc.stdout,encoding='utf-8')
            row = {'arm':name,'repeat':n,'provider':a.provider,'model':model,'planner':a.planner,'exit_code':proc.returncode}
            if log.exists():
                m=summarise(log)
                row.update(cases_passed=m['eval']['passed'],cases_total=m['eval']['total'],
                    by_category=m['eval']['by_category'],llm_calls=m['llm_calls'],real_llm_calls=m['real_llm_calls'],
                    failed_llm_calls=m['failed_llm_calls'],token_sources=m['token_sources'],tokens=m['tokens'],
                    llm_latency_ms=m['latency_ms'],turn_latency_ms=m['turn_latency_ms'],validation=m['validation'],
                    false_success_count=m['safety']['false_success_count'],unconfirmed_commits=m['safety']['unconfirmed_commits'],
                    monthly_cost=monthly_cost(log))
            else:
                row['error']='No evaluation log; see console output'
            rows.append(row)
            # Incremental summary survives interruption; raw logs never edited.
            (out/'comparison.json').write_text(json.dumps(rows,indent=2)+'\n',encoding='utf-8')
            print(f"{stem}: {row.get('cases_passed','unavailable')}/{row.get('cases_total','-')}",flush=True)
    # Baseline is intentionally weaker, but a missing/incomplete/unsafe baseline
    # is still an invalid experiment. Lower quality in other arms is visible.
    return int(any(r.get('cases_total')!=30 or r.get('false_success_count') or r.get('unconfirmed_commits') or
                   r.get('failed_llm_calls') or (r['exit_code']!=0 and r['arm']!='baseline') for r in rows))

if __name__=='__main__':
    raise SystemExit(main())
