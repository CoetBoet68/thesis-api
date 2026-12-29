"""Rebuild paired component comparisons and controlled service measurements offline."""
import json,re,sys
from pathlib import Path
from collections import Counter
import numpy as np
from scipy.stats import binomtest
from route import literal, HERE

def read(path):
    return list(map(json.loads,path.read_text().splitlines()))

def normalized(row):
    if row["terminal"]=="error":return {"op":"refuse"}
    if row["terminal"]=="abstain":return None
    if row.get("shortcut"):
        return {"op":dict(jira="tasks",calendar="events",github="open").get(row['shortcut'])}
    e,b=row.get("endpoint"),row.get("body",{})
    if e=="/jira/issues:search":
        if "issue_id" in b:return dict(op="issue",key=b["issue_id"])
        return dict(op="tasks") if b.get("issue_types")==["Task"] else None
    if e=="/jira/issues/comments:list":return dict(op="comments",key=b.get("issue_id"))
    if e=="/jira/issues/comments:add":return dict(op="comment",key=b.get("issue_id"),text=b.get("body"))
    if e=="/jira/issues:create" and b.get("issuetype","").lower()=="task" and b.get("project")=="KAN":
        return dict(op="create",text=b.get("summary"))
    if b.get("owner")!="team":return None
    if e=="/github/pulls:get":return dict(op="pull",repo=b.get("repo"),number=b.get("pull_number"))
    if e=="/github/pulls:list" and b.get("state")=="open":
        if b.get("pull_filter") and "repo" not in b:return dict(op="personal",filter=b["pull_filter"])
        if "pull_filter" not in b:return dict(op="open",repo=b.get("repo"))
    return None

def paired(xs,ys,groups):
    delta=np.array(ys,dtype=int)-np.array(xs,dtype=int)
    blocks=sorted(set(groups))
    unit=np.array([delta[np.array(groups)==b].mean() for b in blocks])
    assert len(set(Counter(groups).values()))==1
    boot=np.random.default_rng(42).choice(unit,(20000,len(unit))).mean(axis=1)
    wins=int(sum(unit>0))
    losses=int(sum(unit<0))
    return dict(n=len(xs),base=sum(xs),candidate=sum(ys),change=float(delta.mean()),gains=int(sum(delta>0)),
        losses=int(sum(delta<0)),ci=np.quantile(boot,[.025,.975]).tolist(),blocks=len(blocks),
        p=float(binomtest(wins,wins+losses,.5).pvalue) if wins+losses else 1.)

def fence(row):
    if row['plan'] is not None:return row['plan']
    match=re.fullmatch(r'\s*\x60{3}(?:json)?\s*(\{.*\})\s*\x60{3}\s*',row['raw'],re.S|re.I)
    try:return json.loads(match[1]) if match else None
    except ValueError:return None

def routing(data):
    cases=read(HERE/'challenge.jsonl')
    solo=read(data/'solo.jsonl')
    assert [r["i"] for r in solo]==list(range(len(cases)))
    answers=dict(literal=[literal(r['prompt']) for r in cases],
                 raw=[r['plan'] for r in solo],unfenced=[fence(r) for r in solo])
    stages={}
    for cohort in ['before','after']:
        path=data/(cohort+'.jsonl')
        if not path.exists():continue
        obs=read(path)
        assert len(obs)==3*len(cases)
        for arm in ['pipeline','no_mapper','heuristic']:
            key=cohort+'_'+arm
            actual=sorted([row for row in obs if row['mode']==arm],key=lambda x:x['i'])
            assert [r["i"] for r in actual]==list(range(len(cases)))
            answers[key]=[normalized(r) for r in actual]
            stages[key]=dict(Counter(s for r in actual for s in r.get('stages',[])))
    hits={k:[a==case['expected'] for a,case in zip(out,cases,strict=True)] for k,out in answers.items()}
    blocks=[r['block'] for r in cases]
    scores={k:dict(correct=sum(vals),n=len(vals),
                   operations=dict(Counter(r['expected']['op'] for r,h in zip(cases,vals) if h)),
                   missed=[r["id"] for r,h in zip(cases,vals) if not h]) for k,vals in hits.items()}
    family={k:paired(hits[k],hits['before_pipeline'],blocks) for k in ['literal','raw','before_no_mapper','before_heuristic']}
    running=0
    for i,(name,out) in enumerate(sorted(family.items(),key=lambda x:x[1]['p'])):
        running=max(running,min(1,(len(family)-i)*out['p']))
        out['holm']=running
    extra={'unfenced':paired(hits['unfenced'],hits['before_pipeline'],blocks)}
    if 'after_pipeline' in hits:extra['replay']=paired(hits['before_pipeline'],hits['after_pipeline'],blocks)
    return dict(scores=scores,phases=stages,primary=family,secondary=extra)

def timing(root):
    records=read(root/'load.jsonl')
    assert [r["test"] for r in records]==["two_owners","owner_cleanup","warmup"]+["batch"]*6+["clean"]
    assert records[0]['foreign_reads_blocked']==records[0]['self_checks']==6 and records[1]['removed']==2
    assert records[-1]['n']==72 and [x["clients"] for x in records[3:-1]]==[1,2,4,4,2,1]
    resources=read(root/'resources.jsonl')
    out={}
    for c in [1,2,4]:
        batches=[r for r in records if r.get("clients")==c]
        rows=[x for b in batches for x in b['results']]
        assert [x['case'] for x in rows]==list(range(12))*2
        times=[r['total'] for r in rows]
        stages={k:float(np.median([r['costs'][k] for r in rows])) for k in rows[0]['costs']}
        cpu=[]
        memory=[]
        for b in batches:
            points=[r for r in resources if b['utc']-b['wall'] <= r['utc'] <= b['utc']]
            a,z=points[0],points[-1]
            assert z['cpu_us']>=a['cpu_us']
            cpu.append((z['cpu_us']-a['cpu_us'])/1e6/(z['utc']-a['utc']))
            memory.extend(r['memory'] for r in points)
        assert all(0<t<30000 for t in times)
        out[c]=dict(n=len(rows),ms=float(np.median(times)),p95=float(np.quantile(times,.95)),
            requests_s=len(times)/sum(b['wall'] for b in batches),llm_cores=float(np.mean(cpu)),
            llm_peak_sampled_mib=max(memory)/2**20,median_stages_ms=stages,
            **{metric:sum(r[metric] for r in rows) for metric in ('intent_exact','mapping_exact','reply_exact')})
    return out
if __name__=="__main__":
    data=Path(sys.argv[1]) if len(sys.argv)>1 else HERE/'evidence'
    print(json.dumps(dict(**routing(data),loads={r.name:timing(r) for r in sorted(data.glob('*-load'))}),indent=2))
