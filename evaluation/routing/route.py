from pathlib import Path
import re
HERE=Path(__file__).resolve().parent

def literal(q):
    """Fixed keyword and literal slot baseline. Uses no models, history or provider."""
    lower=q.lower()
    keys=re.findall(r'\bKAN-\d+\b',q)
    refusal=dict(op='refuse')
    if len(keys)>1 or 'delete' in lower:return refusal
    if 'calendar' in lower:return dict(op='events')
    if 'comment' in lower:
        if not keys:return refusal
        if ':' in q:return dict(op='comment',key=keys[0],text=q.split(':',1)[1].strip())
        return dict(op='comments',key=keys[0])
    if 'jira' in lower:
        if 'create' in lower and '"' in q:return dict(op='create',text=q.split('"')[1])
        if keys:return dict(op='issue',key=keys[0])
        return dict(op='tasks')
    repo=re.search(r'team/([a-z]+)(?:#(\d+))?',q)
    if repo:
        if repo[2]:return dict(op='pull',repo=repo[1],number=int(repo[2]))
        return dict(op='open',repo=repo[1])
    if 'pr' in lower or 'pull request' in lower:
        for pattern,name in [('assigned to me','assigned'),('my review','requested'),('opened by me','authored'),('requiring review','required')]:
            if pattern in lower:return dict(op='personal',filter=name)
    return refusal
