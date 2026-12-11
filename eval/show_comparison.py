"""Print the saved comparison.json for the demo; never modifies evidence."""
import argparse
import json
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('comparison', type=Path)
    args = parser.parse_args(argv)
    rows = json.loads(args.comparison.read_text(encoding='utf-8'))
    if not isinstance(rows, list) or not rows:
        parser.error('No comparison arms found')
    print('Recorded results (not a new benchmark)')
    print('Provider(s): ' + ', '.join(sorted({str(r.get('provider', '?')) for r in rows})))
    print(f"{'Arm':29} {'Model':16} {'Cases':8} {'Real/All':9} {'Tokens':>10} {'p50 ms':>9} {'Errors':>7}")
    print('-' * 96)
    for r in rows:
        tag = r.get('arm', '?') + (f" (r{r['repeat']})" if r.get('repeat', 1) > 1 else '')
        tokens = r.get('tokens', {})
        print(f"{tag:29} {str(r.get('model','?')):16} "
              f"{str(r.get('cases_passed','?'))+'/'+str(r.get('cases_total','?')):8} "
              f"{str(r.get('real_llm_calls','?'))+'/'+str(r.get('llm_calls','?')):9} "
              f"{str(tokens.get('total','?')):>10} "
              f"{str(r.get('turn_latency_ms',{}).get('p50','?')):>9} "
              f"{str(r.get('failed_llm_calls','?')):>7}")
    print('\nHard cases, validation, safety and monthly projection (6000 turns)')
    for r in rows:
        c = r.get('by_category', {})
        v = r.get('validation', {})
        m = r.get('monthly_cost', {})
        def score(key):
            d = c.get(key, {})
            return f"{d.get('passed','?')}/{d.get('total','?')}"
        print(f"\n{r.get('arm','?')} / repeat {r.get('repeat',1)}")
        print(f"  missing details {score('missing_details')}; multiple asks {score('multi_ask')}; multi-step {score('multi_step')}")
        print(f"  first pass {v.get('first_pass_ok','?')}/{v.get('first_pass_total','?')}; repairs {v.get('repairs_succeeded','?')}/{v.get('repairs_attempted','?')}")
        print(f"  false success {r.get('false_success_count','?')}; unconfirmed commits {r.get('unconfirmed_commits','?')}; exit {r.get('exit_code','?')}")
        print(f"  token source counts {r.get('token_sources',{})}; monthly tokens {m.get('monthly_tokens','?')}; monthly API INR {m.get('monthly_cost_inr','?')}")
        if r.get('error'):
            print(f"  ERROR: {r['error']}")
    print('\nReal/All counts attempted real-provider calls, including failures; check Errors and token sources.')
    print('Stub counts are estimates. Local API charge excludes electricity, equipment and hosting.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
