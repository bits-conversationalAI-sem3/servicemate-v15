"""Fixed synthetic first-session workload; compare what each strategy retains."""
from pathlib import Path
import argparse
import json
from servicemate.memory.state import Turn
from servicemate.memory.short_term import WindowStrategy, SummaryStrategy, BudgetManager, Block
from servicemate.memory.long_term import TfidfRetriever, RecencyRetriever, Episode
from servicemate.llm.client import count_tokens, TOKEN_COUNT_METHOD
from servicemate.obs.logger import RunLogger


def main():
    p=argparse.ArgumentParser(); p.add_argument('--log',required=True); a=p.parse_args()
    if Path(a.log).exists(): p.error('Choose a new log path')
    log=RunLogger(a.log,run_id='memory-comparison')
    turns=[]
    for text in ['I prefer morning slots','Please remember the clubhouse birthday booking','Check my dues','What is the latest policy?','I need the lift repaired','Check the availability on 2026-11-20','What are my dues now?']:
        turns.extend([Turn('user',text),Turn('assistant','I can help with that. Please provide any missing details.')])
    for strategy in (WindowStrategy(),SummaryStrategy()):
        rendered=strategy.render(turns)
        log._write('memory_comparison', strategy=strategy.name,tokens=count_tokens(rendered),token_source=TOKEN_COUNT_METHOD,retains_morning='morning' in rendered,retains_lift='lift' in rendered,retains_recent_dues='dues now' in rendered)
    for policy in ('priority','proportional'):
        blocks=[Block('system','System instructions '*12,100,True,False),Block('rules','Current rules '*10,99,True),Block('facts','Preferred morning slots '*20,60),Block('episodes','Birthday booking note '*25,40),Block('history','Recent dues history '*50,20),Block('turn','Check my dues',98,True)]
        prompt, report=BudgetManager(limit=650,reply_reserve=100,policy=policy).assemble(blocks)
        log._write('budget_comparison',policy=policy,tokens=report.total_tokens,cut=report.cut,retains_preference='Preferred morning' in prompt,retains_rules='Current rules' in prompt)
    for retriever in (TfidfRetriever(),RecencyRetriever()):
        episodes=[Episode('birthday','2026-09-10','clubhouse birthday booking'),Episode('dues','2026-10-12','maintenance dues'),Episode('lift','2026-11-05','lift repair complaint')]
        hits=retriever.rank('clubhouse birthday',episodes,1)
        log._write('retrieval_comparison',strategy=retriever.name,hit_at_1=bool(hits and hits[0].episode_id=='birthday'))
    print(Path(a.log).read_text())

if __name__=='__main__': main()
